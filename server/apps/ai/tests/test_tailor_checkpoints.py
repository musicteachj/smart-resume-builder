import pytest
from django.db import connection
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from apps.ai.tailor import checkpoints


class _State(TypedDict):
    value: int


@pytest.mark.django_db(transaction=True)
def test_checkpoint_tables_exist_after_migrate():
    with connection.cursor() as cur:
        cur.execute("select to_regclass('public.checkpoints'), to_regclass('public.checkpoint_writes')")
        assert all(cur.fetchone())


@pytest.mark.django_db(transaction=True)
def test_saver_roundtrip_and_delete_thread():
    builder = StateGraph(_State)
    builder.add_node("double", lambda state: {"value": state["value"] * 2})
    builder.add_edge(START, "double")
    builder.add_edge("double", END)
    config = {"configurable": {"thread_id": "t1"}}

    with checkpoints.open_saver() as saver:
        graph = builder.compile(checkpointer=saver)
        graph.invoke({"value": 21}, config)
        assert graph.get_state(config).values == {"value": 42}

    checkpoints.delete_thread("t1")

    with checkpoints.open_saver() as saver:
        graph = builder.compile(checkpointer=saver)
        assert graph.get_state(config).values == {}
