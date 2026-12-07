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


def test_conninfo_forwards_connect_timeout():
    assert "connect_timeout=5" in checkpoints.conninfo()


@pytest.mark.django_db(transaction=True)
def test_post_migrate_setup_is_idempotent():
    from apps.ai.apps import setup_checkpoint_tables

    setup_checkpoint_tables(using="default")
    setup_checkpoint_tables(using="default")
    with connection.cursor() as cur:
        cur.execute("select to_regclass('public.checkpoints'), to_regclass('public.checkpoint_writes')")
        assert all(cur.fetchone())


def test_post_migrate_setup_skips_other_databases(monkeypatch):
    from apps.ai.apps import setup_checkpoint_tables

    monkeypatch.setattr(checkpoints, "open_saver", lambda: (_ for _ in ()).throw(AssertionError("ran")))
    setup_checkpoint_tables(using="other")


def test_migration_is_non_atomic():
    import importlib

    module = importlib.import_module("apps.ai.migrations.0006_tailor_checkpoints")
    assert module.Migration.atomic is False


@pytest.mark.parametrize(
    "name", ["LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"]
)
def test_settings_force_langsmith_tracing_off(monkeypatch, name):
    import importlib

    import config.settings as project_settings

    monkeypatch.setenv(name, "true")
    importlib.reload(project_settings)
    import os

    assert os.environ[name] == "false"
