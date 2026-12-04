"""Deleting a chat (pilot, issue 4: after deleting the open chat its text and files stayed on the screen, and chats
came back without an owner): running work stops first, then the chat goes, then tabs still showing it leave it."""

import asyncio

import pytest

from src import ui_activity


@pytest.fixture
def activity(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_activity, "status_file", lambda: tmp_path / "ui_activity.json")
    monkeypatch.setattr(ui_activity, "_chat_id", lambda: asyncio.current_task().get_name())  # task name = chat id
    return ui_activity


def test_stopping_a_chat_cancels_only_its_handlers_and_waits_for_them(activity):
    events = []

    @activity.tracked
    async def answer(text):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)          # e.g. the v3 turn stopping its container
            events.append(f"stopped {text}")
            raise
        events.append(f"done {text}")

    async def scenario():
        a = asyncio.create_task(answer("a"), name="chat-a")
        b = asyncio.create_task(answer("b"), name="chat-b")
        await asyncio.sleep(0.01)
        assert set(activity._chat_tasks) == {"chat-a", "chat-b"}
        assert await activity.stop_chat("chat-a", timeout=5) == 1
        assert a.cancelled() and events == ["stopped a"]      # waited until it had ended
        assert not b.done() and "chat-a" not in activity._chat_tasks
        assert await activity.stop_chat("chat-x", timeout=5) == 0
        b.cancel()
        await asyncio.gather(b, return_exceptions=True)
        assert activity._chat_tasks == {}

    asyncio.run(scenario())


def test_deleting_a_chat_stops_its_work_then_deletes_then_moves_open_tabs(activity, tmp_path, monkeypatch):
    pytest.importorskip("chainlit")
    from chainlit import session as cl_session

    from src import ui_history
    from src.chat_store import ChatStore

    store = ChatStore(tmp_path / "chats.sqlite")
    admin = store.create_user("admin")
    for chat in ("t1", "t2"):
        store.update_thread(chat, user_id=admin["id"], name=chat)
        store.upsert_step({"id": f"{chat}-s1", "threadId": chat, "type": "user_message", "output": "Cześć"})
    order, told = [], []
    monkeypatch.setattr(ui_history, "delete_chat_files", lambda chat: order.append(f"files {chat}") or [])

    class Tab:
        def __init__(self, thread_id):
            self.thread_id = thread_id

        async def emit(self, event, data):
            told.append((self.thread_id, event, data))

    for key, thread in (("tab-1", "t1"), ("tab-2", "t1"), ("tab-3", "t2")):
        monkeypatch.setitem(cl_session.ws_sessions_id, key, Tab(thread))

    @activity.tracked
    async def answer():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:   # the stopped turn still writes its "stopped" step, before the chat goes
            store.upsert_step({"id": "t1-s2", "threadId": "t1", "type": "assistant_message", "output": "⏹"})
            order.append("work stopped")
            raise

    async def scenario():
        running = asyncio.create_task(answer(), name="t1")
        await asyncio.sleep(0.01)
        await ui_history.HistoryDataLayer(store).delete_thread("t1")
        assert running.cancelled()

    asyncio.run(scenario())
    assert order == ["work stopped", "files t1"]
    assert store.get_thread("t1") is None and store.is_deleted("t1")
    store.update_thread("t1", metadata={"env": "{}"})      # the tab's session saved on disconnect: still gone
    assert store.get_thread("t1") is None and store.get_thread("t2") is not None
    assert told == [("t1", "window_message", {"hapilot": "chat_deleted"})] * 2
    store.close()
