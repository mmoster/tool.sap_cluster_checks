"""Review plan V2: lib/steps.py was split into steps (orchestration),
phase_hooks, step_report and run_summary. The documented pipeline API
stays importable from lib.steps, and each name is the object of the
module that owns it (no stale copies)."""

import sap_cluster_checks.lib.phase_hooks as phase_hooks
import sap_cluster_checks.lib.run_summary as run_summary
import sap_cluster_checks.lib.step_report as step_report
import sap_cluster_checks.lib.steps as steps

OWNERS = {
    phase_hooks: [
        "post_config_phase1",
        "post_pacemaker_phase1",
        "post_sap_phase1",
        "post_sap_phase2",
        "post_phase_hook",
        "adjust_severity_for_standby",
        "extract_hana_resource_state",
        "detect_phantom_stopped_resources",
        "get_resource_agent_label",
        "gate_skip_message",
    ],
    step_report: ["step_generate_report"],
    run_summary: [
        "ESSENTIAL_COMMANDS",
        "INSTALL_STEP_KEYS",
        "results_count_line",
        "summarize_check_results",
        "final_install_status",
        "finish_run",
    ],
}


def test_pipeline_api_reexported_from_steps():
    for module, names in OWNERS.items():
        for name in names:
            assert getattr(steps, name) is getattr(module, name), f"steps.{name}"


def test_orchestration_stays_in_steps():
    for name in (
        "run_all_checks",
        "run_step",
        "run_rules_parallel",
        "load_rules_engine",
        "step_access_discovery",
    ):
        assert getattr(steps, name).__module__ == steps.__name__


def test_run_all_checks_hands_the_tail_to_finish_run(monkeypatch, tmp_path):
    """The end-of-run output and exit code come from finish_run."""
    seen = {}

    def fake_finish(check, results, failed_steps, skip_steps):
        seen.update(results=results, failed=failed_steps, skip=skip_steps)
        return 7

    class Check:
        config_dir = tmp_path
        local_mode = True

        def reset_run_state(self):
            pass

        def print_banner(self):
            pass

        def adjust_severity_for_standby(self):
            pass

    monkeypatch.setattr(steps, "finish_run", fake_finish)
    code = steps.run_all_checks(
        Check(), skip_steps=["access", "config", "pacemaker", "sap", "report"]
    )
    assert code == 7
    assert seen == {
        "results": {},
        "failed": [],
        "skip": ["access", "config", "pacemaker", "sap", "report"],
    }
    assert (tmp_path / "last_run_status.yaml").exists(), "status file still written before the tail"
