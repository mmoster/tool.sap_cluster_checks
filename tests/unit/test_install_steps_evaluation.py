"""Installation-step evaluation for the post-run summary (finding 19).

The old summary counted None (step could not be determined - e.g. the
single-node status probe returned early) as missing, claiming
'Installation incomplete (0/7) ... Missing: subscription, repos,
packages, ...' while -i showed everything OK. Unknown is not missing.
"""

from sap_cluster_checks.lib.install_checks import evaluate_install_steps


def test_all_true_counts_seven():
    status = {
        key: True
        for _, key in [
            ("subscription", "subscription_registered"),
            ("repos", "repos_enabled"),
            ("packages", "packages_installed"),
            ("pcsd", "pcsd_running"),
            ("cluster", "cluster_configured"),
            ("stonith", "stonith_configured"),
            ("hana_resources", "hana_resources"),
        ]
    }
    steps_done, missing, unknown = evaluate_install_steps(status)
    assert (steps_done, missing, unknown) == (7, [], 0)


def test_early_return_all_none_is_unknown_not_missing():
    """check_install_status() early return: every field None."""
    steps_done, missing, unknown = evaluate_install_steps({})
    assert steps_done == 0
    assert missing == [], "unknown steps must not be reported as missing"
    assert unknown == 7


def test_definitive_false_is_missing():
    status = {"packages_installed": False}
    steps_done, missing, unknown = evaluate_install_steps(status)
    assert missing == ["packages"]
    assert unknown == 6


def test_stonith_disabled_gets_marker():
    status = {"stonith_configured": False, "stonith_disabled": True}
    _, missing, _ = evaluate_install_steps(status)
    assert "stonith (device disabled!)" in missing


def test_mixed_states():
    status = {
        "subscription_registered": True,
        "repos_enabled": True,
        "packages_installed": True,
        "pcsd_running": True,
        "cluster_configured": True,
        "stonith_configured": False,
        "hana_resources": None,
    }
    steps_done, missing, unknown = evaluate_install_steps(status)
    assert steps_done == 5
    assert missing == ["stonith"]
    assert unknown == 1
