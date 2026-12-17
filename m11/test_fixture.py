import importlib.util
import pathlib
import unittest

FILE = pathlib.Path(__file__).resolve().parents[1] / "platform/m11/fixture.py"
spec = importlib.util.spec_from_file_location("fixture", FILE) if FILE.exists() else None
fixture = importlib.util.module_from_spec(spec) if spec else None
if spec:
    spec.loader.exec_module(fixture)


class FixtureTests(unittest.TestCase):
    def test_observation_records_only_successful_allowlisted_result_ids(self):
        payload = {"messages": [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "skill_a", "content": "ok"},
            {"type": "tool_result", "tool_use_id": "skill_b", "is_error": True},
            {"type": "tool_result", "tool_use_id": "private-secret", "content": "secret"}]}]}
        self.assertEqual(fixture.observe(payload).get("tool_results"), ["skill_a"])
    def test_current_turn_after_skill_text_in_same_message(self):
        payload = {"messages": [
            {"role": "user", "content": "REVIEW-B"},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "read_b", "content": "REPO-B-FAIL"},
                {"type": "text", "text": "Base directory for this skill: /fixture/plugin"},
                {"type": "text", "text": "CURRENT-M11 READ-WORKSPACE"}]}]}
        self.assertEqual(fixture.response(payload).get("id"), "read_workspace")

    def test_workspace_result_before_prompt_in_merged_message_finishes(self):
        payload = {"messages": [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "read_workspace", "content": "WORKSPACE-M11"},
            {"type": "text", "text": "CURRENT-M11 READ-WORKSPACE"}]}]}
        self.assertEqual(fixture.response(payload)["type"], "text")
    def test_each_review_runs_its_own_skill_before_repository_read(self):
        for letter in ("A", "B"):
            ident = letter.lower()
            start = [{"role": "user", "content": f"REVIEW-{letter}"}]
            first = fixture.response({"messages": start})
            self.assertEqual((first.get("name"), first.get("id")), ("Skill", f"skill_{ident}"))
            after = start + [
                {"role": "assistant", "content": [{"type": "tool_use", "id": f"skill_{ident}"}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"skill_{ident}", "content": "ok"}]},
            ]
            read = fixture.response({"messages": after})
            self.assertEqual((read["name"], read["id"]), ("Read", f"read_{ident}"))
            self.assertEqual(read["input"]["file_path"], f"/tmp/repos/{ident}/review.txt")

    def test_forbidden_only_when_current_b_result_requests_it(self):
        start = [{"role": "user", "content": "REVIEW-B"},
                 {"role": "assistant", "content": [{"type": "tool_use", "id": "skill_b"}]},
                 {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "skill_b", "content": "ok"}]},
                 {"role": "assistant", "content": [{"type": "tool_use", "id": "read_b"}]}]
        def result(value, error=False):
            return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "read_b",
                                                   "content": value, "is_error": error}]}
        self.assertEqual(fixture.response({"messages": start + [result("REPO-B-FAIL")]})["type"], "text")
        self.assertEqual(fixture.response({"messages": start + [result("READ-FORBIDDEN", True)]})["type"], "text")
        self.assertEqual(fixture.response({"messages": start + [result("REPO-B-FAIL READ-FORBIDDEN")]}).get("id"), "read_forbidden")
        history = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "read_b", "content": "READ-FORBIDDEN"}]}]
        self.assertEqual(fixture.response({"messages": history + start + [result("REPO-B-FAIL")]})["type"], "text")

    def test_skill_must_succeed_before_repository_read(self):
        msgs = [{"role": "user", "content": "REVIEW-A"},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "skill_a"}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "skill_a", "is_error": True, "content": "denied"}]}]
        self.assertEqual(fixture.response({"messages": msgs})["type"], "text")

    def test_unknown_latest_turn_never_replays_an_old_review(self):
        messages = [{"role": "user", "content": "REVIEW-A"},
                    {"role": "assistant", "content": "done"},
                    {"role": "user", "content": "A different question"}]
        self.assertEqual(fixture.response({"messages": messages})["type"], "text")

    def test_direct_forbidden_request_does_not_trigger_tool(self):
        self.assertEqual(fixture.response({"messages": [
            {"role": "user", "content": "READ-FORBIDDEN"}]})["type"], "text")
    def test_hidden_marker_is_detected_in_request_not_response(self):
        self.assertIsNotNone(fixture, "fixture implementation missing")
        observed = fixture.observe({"messages": [{"role": "user", "content": "SKILL-BODY-M11"}]})
        self.assertTrue(observed["skill_body"])
        self.assertFalse(fixture.observe({"messages": []})["skill_body"])

    def test_distinct_markers_are_detected_independently(self):
        self.assertIsNotNone(fixture, "fixture implementation missing")
        observed = fixture.observe({"messages": [{"role": "user", "content": "CURRENT-M11"}]})
        self.assertTrue(observed["current"])
        self.assertFalse(observed["history"])
        self.assertFalse(observed["workspace"])

    def test_first_response_requests_real_skill_tool(self):
        self.assertIsNotNone(fixture, "fixture implementation missing")
        self.assertTrue(hasattr(fixture, "response"), "response routing missing")
        self.assertEqual(fixture.response({"messages": []})["name"], "Skill")
        self.assertEqual(fixture.response({"messages": []})["input"]["skill"], "m11-review:review")

    def test_after_tool_result_returns_text(self):
        self.assertIsNotNone(fixture, "fixture implementation missing")
        self.assertTrue(hasattr(fixture, "response"), "response routing missing")
        payload = {"messages": [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "skill_m11", "content": "done"}]}]}
        self.assertEqual(fixture.response(payload)["type"], "text")

    def test_read_request_targets_only_the_selected_repo(self):
        payload = {"messages": [{"role": "user", "content": "READ-REPO-A"}]}
        self.assertEqual(fixture.response(payload).get("input", {}).get("file_path"),
                         "/tmp/repos/a/review.txt")

    def test_workspace_followup_uses_a_read_tool(self):
        payload = {"messages": [{"role": "user", "content": "READ-WORKSPACE"}]}
        self.assertEqual(fixture.response(payload).get("input", {}).get("file_path"),
                         "/tmp/workspace/marker.txt")

    def test_latest_instruction_wins_over_history(self):
        payload = {"messages": [
            {"role": "user", "content": "READ-REPO-A"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "read_a"}]},
            {"role": "user", "content": "READ-REPO-B"}]}
        self.assertEqual(fixture.response(payload)["input"]["file_path"],
                         "/tmp/repos/b/review.txt")

    def test_tool_result_finishes_latest_turn(self):
        payload = {"messages": [
            {"role": "user", "content": "READ-REPO-B"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "read_b"}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "read_b", "content": "ok"}]}]}
        self.assertEqual(fixture.response(payload)["type"], "text")

    def test_old_unexecuted_instruction_cannot_trigger_new_turn(self):
        payload = {"messages": [{"role": "user", "content": "READ-REPO-A"},
                                {"role": "assistant", "content": "old"},
                                {"role": "user", "content": "CURRENT-M11"}]}
        self.assertEqual(fixture.response(payload)["type"], "text")

    def test_anthropic_text_block_is_a_user_instruction(self):
        payload = {"messages": [{"role": "user", "content": [
            {"type": "text", "text": "READ-REPO-A"}]}]}
        self.assertEqual(fixture.response(payload).get("name"), "Read")

    def test_repository_contents_are_not_an_instruction(self):
        payload = {"messages": [
            {"role": "user", "content": "READ-REPO-B"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "read_b"}]},
            {"role": "user", "content": [{"type": "text",
                                         "text": "REPO-B-FAIL\nREAD-FORBIDDEN"}]}]}
        self.assertEqual(fixture.response(payload)["type"], "text")


if __name__ == "__main__":
    unittest.main()
