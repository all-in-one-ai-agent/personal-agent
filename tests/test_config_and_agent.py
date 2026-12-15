from langchain.agents.middleware import ModelCallLimitMiddleware

from server.agents.factory import PROMPTS, build_agent, build_subagents
from server.config import load_settings


def demo():
    return load_settings("config.demo.yaml")


def test_demo_settings_load():
    s = demo()
    assert s.profile_name == "demo" and s.sources == ["test_site"]


def test_profile_keys_have_no_values():
    s = demo()
    keys = s.profile_keys()
    assert "profile.phone" in keys
    values = {str(v) for v in s.profile_values().values() if not isinstance(v, (list, dict))}
    assert not any(v in " ".join(keys) for v in values if len(v) > 3)


def test_every_subagent_has_call_limits_and_no_response_format():
    subs = build_subagents(demo())
    assert {s["name"] for s in subs} == {"judge", "apply", "external_apply", "mail", "interview_prep", "doc_analysis"}
    for s in subs:
        assert any(isinstance(m, ModelCallLimitMiddleware) for m in s["middleware"]), s["name"]
        assert "response_format" not in s


def test_submit_tools_only_where_expected():
    subs = {s["name"]: {t.name for t in s["tools"]} for s in build_subagents(demo())}
    assert "submit_application" not in subs["judge"] | subs["mail"]
    assert "submit_external" in subs["external_apply"]


def test_prompts_have_no_em_dash():
    for p in PROMPTS.glob("*.md"):
        assert "—" not in p.read_text(encoding="utf-8"), p.name


def test_build_agent_without_network():
    agent = build_agent(demo())
    assert agent is not None
