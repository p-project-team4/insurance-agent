from shutil import copytree
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from semantic_layer import SemanticResult, resolve
from semantic_layer.claude import claude_interpreter
from semantic_layer.demo import SAMPLE, mock_interpreter
from semantic_layer.service import (
    BUNDLED_CATALOG,
    CatalogPrompt,
    build_prompt,
    load_catalog,
)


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
    assert type(args["system"]) is str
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


def test_identical_catalog_copy_never_sent(tmp_path):
    catalog_dir = copytree(BUNDLED_CATALOG, tmp_path / "catalog")
    assert build_prompt(load_catalog(catalog_dir)) == build_prompt(load_catalog())
    client = Mock()
    interpreter = Mock(wraps=claude_interpreter("test-model", client=client))

    with pytest.raises(ValueError, match="번들 합성 카탈로그만"):
        resolve(SAMPLE, interpreter, catalog_dir=catalog_dir)

    client.messages.parse.assert_not_called()


def test_modified_bundled_prompt_never_sent():
    client = Mock()
    interpret = claude_interpreter("test-model", client=client)
    prompt = CatalogPrompt(
        build_prompt(load_catalog()) + "modified", BUNDLED_CATALOG.resolve()
    )

    with pytest.raises(ValueError, match="번들 합성 카탈로그만"):
        interpret(prompt, SAMPLE.model_dump_json())

    client.messages.parse.assert_not_called()


@pytest.mark.parametrize("link_directory", [False, True])
def test_symlinked_bundle_never_sent(tmp_path, monkeypatch, link_directory):
    external = copytree(BUNDLED_CATALOG, tmp_path / "external")
    bundled = tmp_path.resolve() / "bundled"
    if link_directory:
        bundled.symlink_to(external, target_is_directory=True)
    else:
        copytree(BUNDLED_CATALOG, bundled)
        (bundled / "rules.yaml").unlink()
        (bundled / "rules.yaml").symlink_to(external / "rules.yaml")
    monkeypatch.setattr("semantic_layer.claude.BUNDLED_CATALOG", bundled)
    monkeypatch.setattr("semantic_layer.service.BUNDLED_CATALOG", bundled)
    client = Mock()

    with pytest.raises(ValueError, match="심볼릭 링크"):
        claude_interpreter("test-model", client=client)

    client.messages.parse.assert_not_called()
