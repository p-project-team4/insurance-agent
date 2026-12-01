from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from semantic_layer import SemanticResult, resolve
from semantic_layer.claude import claude_interpreter
from semantic_layer.demo import SAMPLE, mock_interpreter


def test_structured_call():
    client = Mock()
    expected = mock_interpreter("", SAMPLE.model_dump_json())
    client.messages.parse.return_value = SimpleNamespace(
        stop_reason="end_turn", parsed_output=expected
    )
    assert resolve(SAMPLE, claude_interpreter("test-model", client=client)) == expected
    args = client.messages.parse.call_args.kwargs
    assert args["model"] == "test-model"
    assert args["output_format"] is SemanticResult
    assert "<CATALOG>" in args["system"]
    assert args["messages"] == [{"role": "user", "content": SAMPLE.model_dump_json()}]


@pytest.mark.parametrize("stop", ["end_turn", "refusal", "max_tokens"])
def test_incomplete_result(stop):
    client = Mock()
    parsed = (
        None if stop == "end_turn" else mock_interpreter("", SAMPLE.model_dump_json())
    )
    client.messages.parse.return_value = SimpleNamespace(
        stop_reason=stop, parsed_output=parsed
    )
    assert (
        resolve(SAMPLE, claude_interpreter("test-model", client=client)).status
        == "ABSTAIN"
    )


def test_unbundled_prompt_never_sent():
    client = Mock()
    with pytest.raises(ValueError):
        claude_interpreter("test-model", client=client)("local-only catalog", "{}")
    client.messages.parse.assert_not_called()
