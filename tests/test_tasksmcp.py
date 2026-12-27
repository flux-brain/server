"""Offline tests for the Tasks module over Google's MCP server (lib.tasksmcp): the same sync scenarios as
test_tasks.py against a fake server, plus what only this transport has: ids, the shared poll, no deletions, refusals."""
import json

import pytest

import flux_brain.lib.tasksmcp as tm
import flux_brain.tasks as tk
from fakes import Resp
from test_tasks import PAGE, PAGE2, PAGE3, FakeGitHub, settle


class Server:
    """Google's Tasks MCP server as a requests session: tasks {id: MCP task}, positions counted on open tasks only."""

    def __init__(self):
        self.lists, self.t, self.n, self.calls, self.page, self.omit = {}, {}, 0, [], 100, False

    def post(self, url, **kw):
        return Resp(js={"access_token": "at"})

    def request(self, method, url, headers=None, json=None, timeout=None):
        name, a = json["params"]["name"], json["params"]["arguments"]
        self.calls.append(name)
        out = getattr(self, name)(**a)
        return Resp(text="event: message\ndata: " + dumps({"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": out}}))

    def order(self, lid):
        return sorted((t for t in self.t.values() if t["taskListId"] == lid and not t["completed"] and not t["deleted"]),
                      key=lambda t: t["position"])

    def number(self, ts):
        for i, t in enumerate(ts):
            t["position"] = i

    def place(self, t, before):
        ts = [x for x in self.order(t["taskListId"]) if x is not t]
        if before:   # Google refuses a completed predecessor
            assert not self.t[before]["completed"]
        ts.insert([x["id"] for x in ts].index(before) + 1 if before else 0, t)
        self.number(ts)

    def list_task_lists(self, pageSize):
        return {"taskLists": [{"id": i, "title": v} for i, v in self.lists.items()], "hasMoreItems": False}

    def create_task_list(self, title):
        self.n += 1
        self.lists[f"list_{self.n}"] = title
        return {"id": f"list_{self.n}", "title": title}

    def update_task_list(self, taskListId, title):
        self.lists[taskListId] = title
        return {"id": taskListId, "title": title}

    def create_task(self, taskListId, title, description="", precedingTaskId=None):
        self.n += 1
        t = {"id": f"task-{self.n}", "taskListId": taskListId, "title": title, "description": description,
             "completed": False, "deleted": False, "position": -1, "link": f"https://tasks.google.com/task/task-{self.n}?authuser=x"}
        self.t[t["id"]] = t
        self.place(t, precedingTaskId)
        return dict(t)

    def update_task(self, taskId, **f):
        self.t[taskId].update(f)
        return dict(self.t[taskId])

    def complete_task(self, taskId):
        self.t[taskId]["completed"] = True
        self.t[taskId].pop("position", None)
        return dict(self.t[taskId])

    def uncomplete_task(self, taskId):
        self.t[taskId]["completed"] = False
        self.t[taskId]["position"] = -1
        return dict(self.t[taskId])

    def move_task(self, taskId, precedingTaskId=None):
        assert not self.t[taskId]["completed"]
        self.place(self.t[taskId], precedingTaskId)
        return dict(self.t[taskId])

    def get_task(self, taskId):
        return dict(self.t[taskId])

    def list_tasks(self, filter, pageSize, pageToken="0"):
        ts = [dict(t) for t in self.t.values() if not t["deleted"] and (filter["state"] == "ALL" or not t["completed"])]
        i = int(pageToken)
        return {"tasks": ts[i:i + self.page], **({"nextPageToken": str(i + self.page)} if len(ts) > i + self.page else {}),
                **({"omittedContent": {"omittedReasonCounts": [{"omittedCount": 1}]}} if self.omit else {})}


dumps = json.dumps


@pytest.fixture
def sync(monkeypatch, google_token):
    """A Sync over the fake server after the first render of PAGE; every tick polls (no waiting between polls)."""
    monkeypatch.setattr(tk.CFG, "tasks_transport", "mcp")
    monkeypatch.setattr(tm, "POLL_BUDGET", 10 ** 12)
    s = tk.Sync.__new__(tk.Sync)
    s.st, s.gh, s._lists, s.srv = {"projects": {}}, FakeGitHub({"project-x": PAGE}), None, Server()
    s.api = tm.McpTasksApi(s.srv, str(google_token))
    s.tick()
    s.p = s.st["projects"]["project-x"]
    return s


def one(s, notes):
    return next(t for t in s.srv.t.values() if t["description"] == notes)


def titles(s):
    return [t["title"] for t in s.srv.order(tm.mcp_id(s.p["list_id"]))]


def test_ids_round_trip_in_the_rest_form():
    assert tm.rest_id("QQd99_xY-aBc12dE") == "UVFkOTlfeFktYUJjMTJkRQ" and tm.mcp_id("UVFkOTlfeFktYUJjMTJkRQ") == "QQd99_xY-aBc12dE"


def test_task_shape_link_and_email():
    t = tm.to_rest({"id": "a", "title": "T", "description": "^a1b2", "completed": True, "link": "https://tasks.google.com/task/a?authuser=me",
                    "attachments": [{"emailAttachment": {"emailUrl": "https://mail.google.com/mail/#all/thread-f:1/msg-f:1795000000000000000"}}]})
    snap = tk.snapshot([t])[tm.rest_id("a")]
    assert snap["c"] and snap["aid"] == "a1b2" and snap["url"] == "https://tasks.google.com/task/a?sa=6"
    assert tk.email_id(snap["email"]) == format(1795000000000000000, "x")


def test_first_render_in_page_order_then_idle_ticks_only_poll(sync):
    assert titles(sync) == ["Send the recap to the partner", "Read the term sheet, then reply to the lawyer"]
    assert one(sync, "^c3d4")["completed"]
    sync.srv.calls.clear()
    sync.tick(), sync.tick()
    assert sync.srv.calls == ["list_tasks", "list_tasks"]
    assert not [p for p, _ in sync.gh.puts if p.startswith("inbox/")]


def test_owner_edits_one_capture_then_page_catches_up(sync):
    sync.srv.complete_task(one(sync, "^a1b2")["id"])
    lid = tm.mcp_id(sync.p["list_id"])
    sync.srv.create_task(lid, "Call the bank")
    settle(sync)
    caps = [t for p, t in sync.gh.puts if p.startswith("inbox/")]
    assert len(caps) == 1 and "- done ^a1b2: Send the recap" in caps[0] and "- new action: Call the bank" in caps[0]
    sync.gh.pages["project-x"] = PAGE2
    sync.gh.inbox.clear()
    sync.tick()
    assert sync.p["pending"] == {} and one(sync, "^g7h8")["title"] == "Call the bank"
    assert titles(sync) == ["Read the term sheet, then reply to the lawyer", "Call the bank"]


def test_a_tick_stays_while_the_page_catches_up_and_is_never_moved(sync):
    """The server refuses to move a completed task or to place one after it, so the held tick must leave the order."""
    sync.srv.complete_task(one(sync, "^a1b2")["id"])
    settle(sync)
    sync.gh.pages["project-x"] = PAGE.replace("## Log", "- [ ] Another action ^z9z9\n\n## Log")
    sync.tick()
    assert one(sync, "^a1b2")["completed"] and "uncomplete_task" not in sync.srv.calls
    assert titles(sync) == ["Read the term sheet, then reply to the lawyer", "Another action"]


def test_action_gone_from_the_page_is_ticked_off_once_and_forgotten(sync):
    gone = one(sync, "^e5f6")
    sync.gh.pages["project-x"] = PAGE3
    sync.tick()
    assert gone["completed"] and tm.rest_id(gone["id"]) not in sync.p["snapshot"]
    sync.srv.calls.clear()
    sync.api.full = 0          # the hourly full read sees it again
    sync.tick()
    assert "complete_task" not in sync.srv.calls and "unsettled" not in sync.p
    sync.srv.uncomplete_task(gone["id"])   # the owner wants it back: a new action
    settle(sync)
    assert any("Read the term sheet" in t and "new action" in t for p, t in sync.gh.puts if p.startswith("inbox/"))
    sync.srv.complete_task(gone["id"])     # ... and ticks it later: done, not removed
    sync.gh.puts.clear()
    settle(sync)
    assert ["- done" in t and "removed" not in t for p, t in sync.gh.puts if p.startswith("inbox/")] == [True]


def test_deleted_by_the_owner_is_an_edit_a_paging_gap_is_not(sync, monkeypatch):
    real = sync.srv.list_tasks
    monkeypatch.setattr(sync.srv, "list_tasks", lambda **k: {"tasks": real(**k)["tasks"][1:]})
    sync.tick()
    assert "unsettled" not in sync.p and "get_task" in sync.srv.calls
    monkeypatch.setattr(sync.srv, "list_tasks", real)
    one(sync, "^a1b2")["deleted"] = True
    settle(sync)
    assert any("- removed ^a1b2" in t for _, t in sync.gh.puts)


def test_a_task_the_server_no_longer_knows_is_gone_not_an_error(sync, monkeypatch):
    real, gone = sync.srv.request, one(sync, "^a1b2")["id"]
    del sync.srv.t[gone]

    def request(method, url, headers=None, json=None, timeout=None):
        if json["params"]["name"] == "get_task":
            return Resp(text=dumps({"result": {"isError": True, "content": [{"type": "text", "text": "The task was not found."}]}}))
        return real(method, url, json=json)
    monkeypatch.setattr(sync.srv, "request", request)
    settle(sync)
    assert any("- removed ^a1b2" in t for _, t in sync.gh.puts)


def test_incomplete_or_far_too_short_answers_stop_the_tick(sync):
    sync.srv.omit = True
    with pytest.raises(RuntimeError, match="omitted"):
        sync.tick()
    sync.srv.omit, sync.api.cache, sync.api.known = False, None, 900
    with pytest.raises(RuntimeError, match="not treated as deletions"):
        sync.tick()
    assert "unsettled" not in sync.p


def test_refusal_names_the_code_only(google_token):
    class S(Server):
        def request(self, *a, **k):
            return Resp(400, text='{"error": {"code": -32021, "message": "secret title"}}')
    with pytest.raises(RuntimeError) as e:
        tm.McpTasksApi(S(), str(google_token)).lists()
    assert "-32021" in str(e.value) and "secret" not in str(e.value)


def test_quota_answer_waits_and_retries(google_token, monkeypatch):
    waits, srv = [], Server()
    real, left = srv.request, [429, 429]
    srv.request = lambda *a, **k: Resp(left.pop(), text="quota") if left else real(*a, **k)
    monkeypatch.setattr(tm.time, "sleep", waits.append)
    assert tm.McpTasksApi(srv, str(google_token)).lists() == [] and waits == [5, 10]


def test_a_day_of_polls_stays_inside_the_limit(google_token, monkeypatch):
    """A medium and a large account, at one tick every 150 s for a day."""
    for opened, total in ((450, 1500), (1200, 2600)):
        srv, now = Server(), [1000.0]
        srv.t = {f"t{i}": {"id": f"t{i}", "taskListId": "l", "title": "x", "completed": i >= opened, "deleted": False} for i in range(total)}
        monkeypatch.setattr(tm.time, "time", lambda: now[0])
        api = tm.McpTasksApi(srv, str(google_token))
        for _ in range(576):
            api.refresh()
            now[0] += 150
        assert 1000 < len(srv.calls) < 4500, len(srv.calls)


def test_transport_choice(flux_home):
    base = '[vault]\nrepo = "o/v"\n'
    assert flux_home(base).tasks_transport == "rest"
    assert flux_home(base + '[tasks]\ntransport = "mcp"\n').tasks_transport == "mcp"
    with pytest.raises(SystemExit):
        flux_home(base + '[tasks]\ntransport = "x"\n')
