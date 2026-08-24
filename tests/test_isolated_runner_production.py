import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skills.pixsembly.scripts.pixsembly import isolated as isolated_module
from skills.pixsembly.scripts.pixsembly.isolated import (
    IsolationSpec,
    RuntimeUnavailable,
    build_container_argv,
    run_isolated,
)


class ProductionIsolatedRunnerTests(unittest.TestCase):
    def test_unavailable_runtime_does_not_invoke_process_runner(self) -> None:
        called: list[bool] = []

        def forbidden_process(_argv):
            called.append(True)
            raise AssertionError("host process must not run")

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeUnavailable, "runtime unavailable"):
                run_isolated(
                    IsolationSpec(
                        image="example@sha256:" + "a" * 64,
                        command=["npm", "test"],
                        project_copy=Path(directory),
                    ),
                    runtime_detector=lambda: None,
                    process_runner=forbidden_process,
                )

        self.assertEqual(called, [])

    def test_container_command_uses_the_production_isolation_controls(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            secret_dir = Path(directory) / "secrets"
            secret_dir.mkdir()
            (secret_dir / "API_TOKEN").write_text("redacted", encoding="utf-8")
            argv = build_container_argv(
                runtime="docker",
                spec=IsolationSpec(
                    image="example@sha256:" + "a" * 64,
                    command=["npm", "test"],
                    project_copy=Path(directory),
                    cwd="app",
                    network="isolated",
                    network_name="pixsembly-test",
                    env_names=("NODE_ENV",),
                    secret_names=("API_TOKEN",),
                    secret_dir=secret_dir,
                ),
            )

        for flag in (
            "--rm",
            "--init",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user",
            "--pids-limit",
            "--cpus",
            "--memory",
            "--network",
            "--tmpfs",
            "--workdir",
        ):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--network") + 1], "pixsembly-test")
        self.assertEqual(argv[argv.index("--workdir") + 1], "/workspace/app")
        self.assertIn("--env", argv)
        self.assertIn("NODE_ENV=", argv)
        self.assertIn("/run/secrets", " ".join(argv))
        self.assertNotIn("API_TOKEN", argv)
        self.assertNotIn("--no-sandbox", argv)

    def test_no_sandbox_is_rejected_before_process_runner(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "no-sandbox"):
                build_container_argv(
                    runtime="docker",
                    spec=IsolationSpec(
                        image="example@sha256:" + "a" * 64,
                        command=["chromium", "--no-sandbox"],
                        project_copy=Path(directory),
                    ),
                )

    def test_proxy_network_requires_an_explicit_isolated_proxy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "proxy network"):
                build_container_argv(
                    runtime="docker",
                    spec=IsolationSpec(
                        image="example@sha256:" + "a" * 64,
                        command=["npm", "test"],
                        project_copy=Path(directory),
                        network="proxy",
                    ),
                )

    def test_network_destinations_are_recorded_on_the_container(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            argv = build_container_argv(
                runtime="docker",
                spec=IsolationSpec(
                    image="example@sha256:" + "a" * 64,
                    command=["npm", "test"],
                    project_copy=Path(directory),
                    network="isolated",
                    network_name="pixsembly-test",
                    network_destinations=("registry.npmjs.org:443", "api.example.test:443"),
                ),
            )

        label_index = argv.index("--label")
        self.assertEqual(
            argv[label_index + 1],
            "pixsembly.network-destinations=api.example.test:443,registry.npmjs.org:443",
        )

    def test_network_destinations_without_an_enforced_policy_stop_production_execution(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeUnavailable, "enforcement"):
                run_isolated(
                    IsolationSpec(
                        image="example@sha256:" + "a" * 64,
                        command=["npm", "test"],
                        project_copy=Path(directory),
                        network="isolated",
                        network_name="pixsembly-test",
                        network_destinations=("registry.npmjs.org:443",),
                    ),
                    runtime_detector=lambda: "docker",
                )

    def test_network_policy_without_a_protected_instance_check_stops_production_execution(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            policy = {
                "enforced": True,
                "mode": "isolated",
                "network_name": "pixsembly-test",
                "network_instance_id": "controller-instance-1",
                "destinations": ["registry.npmjs.org:443"],
                "rules_sha256": "sha256:" + "a" * 64,
            }
            with patch.object(isolated_module, "verify_network_policy_receipt", return_value=policy), patch.dict(
                os.environ, {"PIXSEMBLY_NETWORK_INSTANCE_ID": "different-instance"}, clear=False
            ):
                with self.assertRaisesRegex(RuntimeUnavailable, "network instance"):
                    run_isolated(
                        IsolationSpec(
                            image="example@sha256:" + "a" * 64,
                            command=["npm", "test"],
                            project_copy=Path(directory),
                            network="isolated",
                            network_name="pixsembly-test",
                            network_destinations=("registry.npmjs.org:443",),
                            network_policy_receipt=policy,
                        ),
                        runtime_detector=lambda: "docker",
                    )

    def test_network_none_rejects_destinations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "network none"):
                build_container_argv(
                    runtime="docker",
                    spec=IsolationSpec(
                        image="example@sha256:" + "a" * 64,
                        command=["npm", "test"],
                        project_copy=Path(directory),
                        network_destinations=("registry.npmjs.org:443",),
                    ),
                )


if __name__ == "__main__":
    unittest.main()
