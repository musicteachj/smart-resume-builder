import pytest

from .fakes import _response, _text


def test_fake_script_orders_and_rejects_extra_call(fake_script):
    first, second = _response(_text("a")), _response(_text("b"))
    boom = RuntimeError("boom")
    client = fake_script(first, second, boom)
    assert client.messages.create(model="m") is first
    assert client.beta.messages.create(model="m", betas=["x"]) is second
    with pytest.raises(RuntimeError):
        client.messages.create(model="m")
    assert [c["model"] for c in client.messages.calls] == ["m", "m", "m"]
    with pytest.raises(pytest.fail.Exception, match="beyond the script"):
        client.messages.create(model="m")
