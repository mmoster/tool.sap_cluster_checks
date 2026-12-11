"""E4 (Review Round 2): temp-file leaks.

The interactive and command-line hosts flows wrote /tmp hosts files
with NamedTemporaryFile(delete=False) and never removed them - the
customer's cluster hostnames accumulated in /tmp. And the -D restart
uses os.execv, which bypasses atexit handlers, so even an atexit-only
cleanup would leak there.

Contract: written temp files are registered for cleanup, cleanup runs
at exit AND explicitly before every execv restart, and cleanup never
raises for already-deleted files (negative path).
"""


from sap_cluster_checks.lib.utils import (
    cleanup_temp_files,
    register_temp_file_for_cleanup,
    write_temp_hosts_file,
)


class TestTempHostsFile:
    def test_writes_and_registers(self, tmp_path):
        # registration list starts empty for this test's file
        path = write_temp_hosts_file(["hana-03", "hana-04"])
        with open(path) as f:
            assert f.read() == "hana-03\nhana-04\n"
        register_temp_file_for_cleanup(path)  # already registered once - fine

        cleanup_temp_files()
        import os

        assert not os.path.exists(path), "cleanup must remove the registered temp file"

    def test_cleanup_never_raises_for_missing_files(self, tmp_path):
        # negative: a file already gone (deleted elsewhere) must not
        # break cleanup of the remaining ones

        gone = tmp_path / "gone.txt"
        present = tmp_path / "present.txt"
        present.write_text("x")
        register_temp_file_for_cleanup(str(gone))
        register_temp_file_for_cleanup(str(present))

        cleanup_temp_files()  # must not raise

        assert not present.exists(), "the remaining file is still removed"


class TestExecvRestartCleansUp:
    """Both restart sites go through restart_process_without_flags
    (E8), which calls cleanup_temp_files before execv - that invariant
    is pinned in test_e5_e7_e8_flows. Here: the restart helper must not
    leave registered files behind."""

    def test_restart_helper_cleans_temp_files(self, tmp_path):
        import os
        import sys
        from unittest.mock import patch

        from sap_cluster_checks.lib.utils import (
            restart_process_without_flags,
            write_temp_hosts_file,
        )

        path = write_temp_hosts_file(["hana-03"])
        with patch("sap_cluster_checks.lib.utils.os.execv"):
            with patch.object(sys, "argv", ["/usr/local/bin/sap-hc", "-D"]):
                restart_process_without_flags()
        assert not os.path.exists(path), (
            "the exec restart must remove the registered hosts file - "
            "atexit handlers never run past execv"
        )
