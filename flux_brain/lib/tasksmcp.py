"""Google Tasks through Google's own MCP server instead of the REST API (2026-12-27).

Why: from 2027-02-01 Google's Workspace AI Tools Addendum wants tools that feed an AI model to use its MCP servers.
Choose it with `[tasks] transport = "mcp"`; "rest" stays the default. Same methods and same data shapes as
`tasks.TasksApi`, so the sync logic and its state file do not know which one is in use.

What differs from REST, all checked on live data 2026-12-27:
- Ids: a REST id is the base64url form of the MCP id. This class speaks REST ids to its caller, so a state file
  written by either transport stays valid for the other.
- Limit: 5,000 requests a day per Cloud project, one per call (REST: 50,000), and 30 writes a minute, so one poll reads the OPEN tasks of all lists
  together. A task that left the open set is looked up by id; completed tasks are re-read once an hour.
- Deleting needs a person's approval, which a service cannot give: `can_delete` is False and the sync completes the
  task instead. Completed tasks have no position and cannot be moved: `orders_completed` is False.
"""
import base64
import json
import re
import time

from .common import log
from .google import GoogleToken

URL = "https://tasksmcp.googleapis.com/mcp/v1self"   # v1self: only calls that never wait for a person
POLL_BUDGET = 3500       # requests a day for polling; the rest of the 5,000 is for writes and the hourly full read
FULL_EVERY = 3600        # seconds between two reads of ALL tasks (completed ones included)
MAX_LOOKUPS = 20         # more tasks than this gone at once: read everything rather than look each one up


def rest_id(mcp_id):
    return base64.urlsafe_b64encode(mcp_id.encode()).decode().rstrip("=")


def mcp_id(rid):
    return base64.urlsafe_b64decode(rid + "=" * (-len(rid) % 4)).decode()


def email_link(url):
    """REST links an email by its hex message id; MCP by `msg-f:<the same id in decimal>`. `tasks.email_id` reads hex."""
    m = re.search(r"msg-f:(\d+)", url)
    return f"https://mail.google.com/mail/#all/{int(m.group(1)):x}" if m else url


def to_rest(t):
    """An MCP task in the shape of a REST task (only the fields the sync reads)."""
    out = {"id": rest_id(t["id"]), "title": t.get("title") or "", "notes": t.get("description") or "",
           "status": "completed" if t.get("completed") else "needsAction"}
    if t.get("link"):
        out["webViewLink"] = t["link"].split("?")[0] + "?sa=6"   # REST's form; MCP's query names the account
    links = [{"type": "email", "link": email_link(a["emailAttachment"]["emailUrl"])} for a in t.get("attachments") or []
             if (a.get("emailAttachment") or {}).get("emailUrl")]
    if links:
        out["links"] = links
    return out


class NotFound(RuntimeError):
    """The server does not know this id (a task deleted long ago)."""


class McpTasksApi:
    can_delete = False
    orders_completed = False

    def __init__(self, s, token_path, known=0):
        """`known`: how many tasks the saved state holds, so a first answer with far fewer is refused."""
        self.s, self.token, self.known = s, GoogleToken(s, token_path, "Tasks", "flux-tasks-auth"), known
        self.cache = None          # {mcp id: MCP task}, deleted ones left out
        self.polled = self.full = 0.0
        self.pages, self.n = 1, 0

    # ---------- transport ----------
    def tool(self, name, **args):
        """One tool call. 401 -> fresh token once; 429, or 403 with a quota or rate reason -> wait 5, 10, 20, 40 s."""
        for attempt in range(5):
            self.n += 1
            r = self.s.request("POST", URL, timeout=30, headers={
                **self.token.headers(), "Accept": "application/json, text/event-stream"}, json={
                "jsonrpc": "2.0", "id": self.n, "method": "tools/call", "params": {"name": name, "arguments": args}})
            if r.status_code == 401 and attempt == 0:
                self.token.reset()
                continue
            if attempt < 4 and (r.status_code == 429 or r.status_code == 403 and re.search(r"quota|rate.?limit", r.text, re.I)):
                wait = 5 * 2 ** attempt
                log(f"tasks: HTTP {r.status_code} on {name}, waiting {wait}s")
                time.sleep(wait)
                continue
            break
        if r.status_code >= 400:
            # code only: an error text can quote a task
            code = re.search(r'"code":\s*(-?\d+)', r.text)
            raise RuntimeError(f"Tasks MCP {name}: HTTP {r.status_code}{' code ' + code.group(1) if code else ''}")
        m = re.search(r"^data: (.*)$", r.text, re.M)      # plain JSON, or one `data:` line of an event stream
        ans = json.loads(m.group(1) if m else r.text)
        res = ans.get("result") or {}
        if "error" in ans or res.get("isError") or res.get("resultType") == "input_required":
            if res.get("isError") and "not found" in json.dumps(res.get("content") or "").lower():
                raise NotFound(f"Tasks MCP {name}: not found")
            raise RuntimeError(f"Tasks MCP {name}: refused (code {(ans.get('error') or {}).get('code')})")
        data = res.get("structuredContent")
        if data is None:
            data = json.loads(" ".join(c.get("text", "") for c in res.get("content", [])) or "{}")
        if data.get("omittedContent"):
            # items hidden by the approval policy would look deleted by the owner
            raise RuntimeError(f"Tasks MCP {name}: answer incomplete, items omitted by policy")
        return data

    # ---------- reading ----------
    def read(self, state):
        out, token, pages = {}, None, 0
        while True:
            d = self.tool("list_tasks", filter={"state": state}, pageSize=100, **({"pageToken": token} if token else {}))
            pages += 1
            out.update({t["id"]: t for t in d.get("tasks", []) if not t.get("deleted")})
            token = d.get("nextPageToken")
            if not token:
                return out, pages

    def lookup(self, ids, into):
        """Ask for each task by id before believing it is gone: paging is not a snapshot, and a task ticked by the
        owner leaves the open set too."""
        for i in ids:
            try:
                t = self.tool("get_task", taskId=i)
            except NotFound:
                continue
            if not t.get("deleted"):
                into[i] = t

    def refresh(self):
        now = time.time()
        if self.cache is None or now - self.full >= FULL_EVERY:
            return self.refresh_all(now)
        if now - self.polled < self.pages * 86400 / POLL_BUDGET:
            return                                        # many open tasks: skip a tick rather than spend the limit
        fresh, pages = self.read("UNCOMPLETED")
        left = [i for i, t in self.cache.items() if not t.get("completed") and i not in fresh]
        if len(left) > MAX_LOOKUPS:
            return self.refresh_all(now)
        new = {i: t for i, t in self.cache.items() if t.get("completed")}
        self.lookup(left, new)
        new.update(fresh)
        self.cache, self.polled, self.pages = new, now, pages

    def refresh_all(self, now):
        new, _ = self.read("ALL")
        before = len(self.cache) if self.cache is not None else self.known
        if len(new) < before / 2:
            raise RuntimeError(f"Tasks MCP: {len(new)} tasks returned, {before} expected; not treated as deletions")
        missing = [i for i in self.cache or {} if i not in new]
        if len(missing) <= MAX_LOOKUPS:
            self.lookup(missing, new)
        self.cache, self.polled, self.full = new, now, now
        self.pages = sum(not t.get("completed") for t in new.values()) // 100 + 1

    def keep(self, t):
        if self.cache is not None and t.get("id"):
            self.cache[t["id"]] = {**self.cache.get(t["id"], {}), **t}
        return t

    # ---------- the TasksApi methods ----------
    def lists(self):
        d = self.tool("list_task_lists", pageSize=100)
        if d.get("hasMoreItems"):
            raise RuntimeError("Tasks MCP: more than 100 task lists, and the server has no next page")
        return [{"id": rest_id(x["id"]), "title": x["title"]} for x in d.get("taskLists", [])]

    def create_list(self, title):
        return {"id": rest_id(self.tool("create_task_list", title=title)["id"])}

    def rename_list(self, list_id, title):
        return self.tool("update_task_list", taskListId=mcp_id(list_id), title=title)

    def tasks(self, list_id):
        """Tasks of one list from the shared poll, open ones first in the owner's order. No request of its own once
        `refresh()` has run in this tick; writes made since are included."""
        if self.cache is None:
            self.refresh()
        lid = mcp_id(list_id)
        mine = [t for t in self.cache.values() if t.get("taskListId") == lid]
        return [to_rest(t) for t in sorted(mine, key=lambda t: (bool(t.get("completed")), t.get("position") or 0))]

    def create_task(self, list_id, title, notes, done, previous=None):
        lid = mcp_id(list_id)
        t = self.keep({"taskListId": lid, **self.tool(
            "create_task", taskListId=lid, title=title, **({"description": notes} if notes else {}),
            **({"precedingTaskId": mcp_id(previous)} if previous else {}))})
        if done:
            self.keep({"id": t["id"], **self.tool("complete_task", taskId=t["id"]), "completed": True})
        return {"id": rest_id(t["id"])}

    def patch_task(self, list_id, tid, **fields):
        i = mcp_id(tid)
        change = {k: fields[f] for f, k in (("title", "title"), ("notes", "description")) if f in fields}
        if change:
            self.keep({"id": i, **self.tool("update_task", taskId=i, **change), **change})
        if "status" in fields:
            done = fields["status"] == "completed"
            self.keep({"id": i, **self.tool("complete_task" if done else "uncomplete_task", taskId=i), "completed": done})
        return {"id": tid}

    def move_task(self, list_id, tid, previous=None):
        return self.keep(self.tool("move_task", taskId=mcp_id(tid),
                                   **({"precedingTaskId": mcp_id(previous)} if previous else {})))
