import unittest

from skills.pixsembly.scripts.pixsembly.runbook import render_runbook


class RunbookTests(unittest.TestCase):
    def test_missing_facts_are_written_as_pending(self) -> None:
        text = render_runbook({})

        self.assertIn("技术栈：待确认", text)
        self.assertIn("包管理器：待确认", text)
        self.assertEqual(text.count("待确认"), 10)
        self.assertNotIn("实际执行的命令", text)

    def test_recorded_commands_are_grouped_only_when_purpose_is_explicit(self) -> None:
        text = render_runbook(
            {
                "stack": "react",
                "package_manager": "npm@11.0.0",
                "commands": [
                    {
                        "action_id": "project-1:test",
                        "argv": ["npm", "test"],
                        "cwd": ".",
                        "status": "completed",
                        "exit_code": 0,
                    },
                    {
                        "action_id": "project-1:verification",
                        "argv": ["npm", "run", "build"],
                        "cwd": "frontend",
                        "status": "failed",
                        "exit_code": 1,
                    },
                    {
                        "argv": ["node", "scripts/check.mjs"],
                        "cwd": ".",
                        "status": "completed",
                        "exit_code": 0,
                    },
                ],
                "data_access": {
                    "mode": "api",
                    "endpoint": "https://api.example.test/items",
                    "method": "GET",
                    "write_endpoint": "https://api.example.test/items/update",
                },
            }
        )

        self.assertIn("测试命令：\n- `npm test`", text)
        self.assertIn("构建命令：\n- 待确认", text)
        self.assertIn("其他已记录命令：\n\n- `npm run build`", text)
        self.assertIn("退出码：1", text)
        self.assertIn("读取接口：GET https://api.example.test/items", text)
        self.assertIn("通过 `POST https://api.example.test/items/update` 写入", text)


if __name__ == "__main__":
    unittest.main()
