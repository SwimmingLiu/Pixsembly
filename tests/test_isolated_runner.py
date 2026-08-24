import unittest

from prototypes.isolated_runner import (
    IsolationSpec,
    RuntimeUnavailable,
    build_container_argv,
    run_isolated,
)


class IsolatedRunnerTests(unittest.TestCase):
    def test_unavailable_runtime_fails_closed_without_starting_host_process(self) -> None:
        called = []

        def forbidden_process(_argv):
            called.append(True)
            raise AssertionError("host process must not run")

        with self.assertRaisesRegex(RuntimeUnavailable, "runtime unavailable"):
            run_isolated(
                IsolationSpec(image="example@sha256:" + "a" * 64, command=["node", "-e", "1"]),
                runtime_detector=lambda: None,
                process_runner=forbidden_process,
            )

        self.assertEqual(called, [])

    def test_command_contains_required_isolation_controls(self) -> None:
        argv = build_container_argv(
            runtime="docker",
            spec=IsolationSpec(
                image="example@sha256:" + "a" * 64,
                command=["npm", "test"],
                project_copy="/tmp/project-copy",
            ),
        )

        for flag in (
            "--rm",
            "--init",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit",
            "--cpus",
            "--memory",
            "--network",
        ):
            self.assertIn(flag, argv)
        self.assertIn("/tmp/project-copy:/workspace:rw", argv)
        self.assertNotIn("--no-sandbox", argv)

    def test_no_sandbox_is_rejected_before_execution(self) -> None:
        with self.assertRaisesRegex(ValueError, "no-sandbox"):
            build_container_argv(
                runtime="docker",
                spec=IsolationSpec(
                    image="example@sha256:" + "a" * 64,
                    command=["chromium", "--no-sandbox"],
                ),
            )


if __name__ == "__main__":
    unittest.main()
