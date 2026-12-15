from pathlib import Path

from runtime.config import Config
from runtime.run_manifest import apply_run_manifest, load_run_manifest
from runtime import validation_dispatcher


REPO_ROOT = Path(__file__).resolve().parent.parent


def test_deepseek_profile_loads_and_disables_thinking():
    manifest = load_run_manifest(
        REPO_ROOT / "configs" / "team" / "live" / "deepseek_privacy.yaml",
        REPO_ROOT,
    )
    config = apply_run_manifest(
        Config(), manifest, REPO_ROOT / "configs" / "providers"
    )

    assert config.provider_name == "deepseek"
    assert config.base_url == "https://api.deepseek.com"
    assert config.model == "deepseek-flash"
    assert config.judge_model == "deepseek-flash"
    assert config.api_key_env == "DEEPSEEK_API_KEY"
    assert config.model_extra_body == {
        "deepseek-flash": {"thinking": {"type": "disabled"}}
    }


def test_validation_requests_merge_model_extra_body():
    previous = validation_dispatcher._LLM_CONFIG
    try:
        validation_dispatcher.initialize_validation_dispatcher(
            [],
            [],
            REPO_ROOT,
            {
                "model_extra_body": {
                    "deepseek-flash": {"thinking": {"type": "disabled"}}
                }
            },
        )
        assert validation_dispatcher._request_extra_body("deepseek-flash", None) == {
            "thinking": {"type": "disabled"}
        }
    finally:
        validation_dispatcher._LLM_CONFIG = previous
