"""BSIAR A–E 自定义画像的持久化、初始化与角色表达回归测试。

无网络、无真实 LLM、不写正式数据库或会话日志。
运行：python -B tests/test_bsiar_custom_profiles.py [-v]
"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "web"))

from multi_agent.agents import AgentDecision  # noqa: E402
from multi_agent.behavior_constraints import apply_behavior_constraints  # noqa: E402
from multi_agent.graph_builder import MultiAgentRunner  # noqa: E402
from multi_agent.llm_client import (build_preset_context, render_tendency_variant,  # noqa: E402
                                    TENDENCY_RESPONSES, tendency_pool_size,
                                    _BSIAR_HISTORY_MARKS, _BSIAR_POWER_MARKS)
from multi_agent.prompts import build_system_prompt  # noqa: E402
from multi_agent.rubric_profile import state_parameter, validate_profile  # noqa: E402
from multi_agent.state import create_initial_state  # noqa: E402
from multi_agent.supervisor import _agent_logic, _offline_level  # noqa: E402
import database  # noqa: E402


def profile(levels):
    return {"levels": levels}


HIGH = profile({"A": 4, "B": 4, "C": 4, "D": 4, "E": 4})
LOW = profile({"A": 1, "B": 0, "C": 0, "D": 1, "E": 0})
NR = profile({"A": 2, "B": None, "C": 2, "D": 2, "E": None})
NR_CE = profile({"A": 2, "B": 2, "C": None, "D": 2, "E": None})
NR_BC = profile({"A": 2, "B": None, "C": None, "D": 2, "E": None})
MIXED = profile({"A": 4, "B": 4, "C": 4, "D": 1, "E": 1})


class BsiarParameterTests(unittest.TestCase):
    def test_a_e_map_independently_and_nr_is_not_zero(self):
        self.assertEqual(state_parameter(HIGH, "A"), 0.75)
        self.assertEqual(state_parameter(HIGH, "B"), 0.75)
        self.assertEqual(state_parameter(HIGH, "C"), 1.0)
        self.assertEqual(state_parameter(HIGH, "D"), 0.90)
        self.assertEqual(state_parameter(HIGH, "E"), 1.0)
        self.assertIsNone(state_parameter(NR, "B"))
        self.assertIsNone(state_parameter(NR, "E"))
        self.assertIsNone(state_parameter(None, "A"))

    def test_custom_profile_initializes_corresponding_state(self):
        scenario = {"id": "custom_test", "title": "自定义测试", "description": "测试",
                    "rubric_profile": HIGH}
        state = create_initial_state(level=3, scenario=scenario)
        self.assertEqual(state.rubric_profile["levels"], HIGH["levels"])
        self.assertEqual(state.attack_severity, 0.75)
        self.assertEqual(state.persistence, 0.75)
        self.assertEqual(state.power_imbalance, 1.0)
        self.assertEqual(state.victim_distress, 0.90)
        self.assertEqual(state.functional_impairment, 1.0)
        self.assertEqual(state.bullying_intensity, 0.75)
        self.assertEqual(state.derive_bullying_intensity(), 0.75)

    def test_a_alone_controls_intensity(self):
        scenario = {"id": "custom_a_only", "title": "A 独立强度", "description": "测试",
                    "rubric_profile": profile({"A": 1, "B": 4, "C": 4, "D": 4, "E": 4})}
        state = create_initial_state(level=5, scenario=scenario)
        self.assertEqual(state.attack_severity, 0.15)
        self.assertEqual(state.bullying_intensity, 0.15)
        self.assertEqual(state.persistence, 0.75)
        self.assertEqual(state.power_imbalance, 1.0)
        self.assertEqual(state.victim_distress, 0.90)
        self.assertEqual(state.functional_impairment, 1.0)
        state.attack_severity = 0.12
        self.assertEqual(state.derive_bullying_intensity(), 0.12)

    def test_nr_falls_back_without_losing_nr_marker(self):
        scenario = {"id": "custom_nr", "title": "自定义 NR", "description": "测试",
                    "rubric_profile": NR}
        state = create_initial_state(level=3, scenario=scenario)
        self.assertEqual(state.attack_severity, 0.30)
        self.assertEqual(state.persistence, 0.45)
        self.assertEqual(state.victim_distress, 0.40)
        self.assertIsNone(state.functional_impairment)
        self.assertIsNone(state.rubric_profile["levels"]["B"])
        self.assertIsNone(state.rubric_profile["levels"]["E"])

    def test_c_e_nr_stay_unknown_in_state_and_summary(self):
        state = create_initial_state(level=3, scenario={
            "id": "custom_nr_ce", "title": "C/E 未知", "description": "测试",
            "rubric_profile": NR_CE,
        })
        self.assertIsNone(state.power_imbalance)
        self.assertIsNone(state.functional_impairment)
        self.assertIsNone(state.get_internal_states()["power_imbalance"])
        self.assertIsNone(state.get_internal_states()["functional_impairment"])
        self.assertIsNone(state.to_summary_dict()["functional_impairment"])

    def test_generic_scenario_keeps_zero_power_and_impairment(self):
        state = create_initial_state(level=3, scenario={
            "id": "custom_generic", "title": "通用情景", "description": "测试",
        })
        self.assertEqual(state.rubric_profile, {})
        self.assertEqual(state.power_imbalance, 0.0)
        self.assertEqual(state.functional_impairment, 0.0)
        self.assertEqual(state.get_internal_states()["power_imbalance"], 0.0)
        self.assertEqual(state.get_internal_states()["functional_impairment"], 0.0)

    def test_presets_with_same_total_band_can_have_different_parameters(self):
        s4 = create_initial_state(level=3, scenario={"id": "scenario_4", "title": ""})
        s5 = create_initial_state(level=3, scenario={"id": "scenario_5", "title": ""})
        self.assertGreater(s4.persistence, s5.persistence)
        s2 = create_initial_state(level=2, scenario={"id": "scenario_2", "title": ""})
        s3 = create_initial_state(level=2, scenario={"id": "scenario_3", "title": ""})
        self.assertGreater(s2.victim_distress, s3.victim_distress)
        s7 = create_initial_state(level=4, scenario={"id": "scenario_7", "title": ""})
        self.assertEqual(s7.power_imbalance, 1.0)

    def test_runner_keeps_custom_profile_and_applies_a_ceiling(self):
        scenario = {"id": "custom_runner", "title": "自定义运行", "description": "测试",
                    "rubric_profile": LOW}
        runner = MultiAgentRunner(level=1, use_llm=False, scenario=scenario)
        self.assertEqual(runner.state.rubric_profile["levels"], LOW["levels"])
        decision = AgentDecision(should_speak=True, response="", reasoning="测试",
                                 confidence=0.5, reaction_tendency="escalate_severe")
        final, note = apply_behavior_constraints(decision, runner.state, "bully")
        self.assertEqual(final.reaction_tendency, "provoke")
        self.assertTrue(note["applied"])
        self.assertTrue(final.should_speak)


class BsiarLanguageTests(unittest.TestCase):
    def test_prompt_contains_independent_b_c_e_rules(self):
        prompt = build_system_prompt("victim", 5, scenario_title="自定义高风险",
                                     rubric_profile=HIGH)
        self.assertIn("B=4", prompt)
        self.assertIn("C=4", prompt)
        self.assertIn("E≥3", prompt)
        self.assertIn("很难正常学习", prompt)
        self.assertIn("长期、频繁、持续", prompt)
        self.assertIn("显著支配与被支配关系", prompt)
        self.assertIn("本轮必须直接说出", prompt)
        self.assertIn("台词中必须出现", prompt)
        self.assertIn("难以拒绝、难以脱离或不敢求助", prompt)

        low_prompt = build_system_prompt("victim", 1, scenario_title="自定义低风险",
                                         rubric_profile=LOW)
        self.assertIn("B≤1", low_prompt)
        self.assertIn("只演绎眼前这次冲突", low_prompt)
        self.assertIn("C≤1", low_prompt)
        self.assertIn("本轮不得提及因此无法学习、上学或正常生活", low_prompt)

        high_bully_prompt = build_system_prompt("bully", 5, scenario_title="自定义高风险",
                                                rubric_profile=HIGH)
        self.assertIn("A=4：本轮必须体现明确胁迫或攻击", high_bully_prompt)
        self.assertIn("不得降级为普通嘲讽", high_bully_prompt)
        low_bully_prompt = build_system_prompt("bully", 1, scenario_title="自定义低风险",
                                               rubric_profile=LOW)
        self.assertIn("不得出现威胁、强迫、集体惩罚或严重羞辱", low_bully_prompt)

    def test_offline_high_profile_mentions_history_power_and_impairment(self):
        context = build_preset_context(agent_id="victim", level=5, rubric_profile=HIGH)
        text = render_tendency_variant("withdraw_cry", 5, context=context, agent_id="victim")
        self.assertIn("以前也发生过", text)
        self.assertIn("不敢轻易拒绝", text)
        self.assertIn("很难正常上学上课", text)

    def test_offline_low_profile_does_not_invent_history_or_impairment(self):
        context = build_preset_context(agent_id="victim", level=1, rubric_profile=LOW)
        text = render_tendency_variant("weak_protest", 1, context=context, agent_id="victim")
        self.assertNotIn("以前也发生过", text)
        self.assertNotIn("不敢不听", text)
        self.assertNotIn("正常学习", text)

    def test_offline_low_b_c_filters_every_available_variant(self):
        for agent_id in ("bully", "victim", "bystander_a", "bystander_b"):
            context = build_preset_context(agent_id=agent_id, level=1, rubric_profile=LOW)
            for tendency in TENDENCY_RESPONSES:
                for level in range(1, 6):
                    size = tendency_pool_size(tendency, level, agent_id, context)
                    self.assertGreater(size, 0)
                    for index in range(size):
                        with self.subTest(agent=agent_id, tendency=tendency, level=level, index=index):
                            text = render_tendency_variant(tendency, level, index, context, agent_id)
                            self.assertTrue(text)
                            self.assertFalse(any(mark in text for mark in _BSIAR_HISTORY_MARKS), text)
                            self.assertFalse(any(mark in text for mark in _BSIAR_POWER_MARKS), text)

    def test_offline_nr_b_c_do_not_invent_history_or_power(self):
        for agent_id in ("bully", "victim", "bystander_a", "bystander_b"):
            context = build_preset_context(agent_id=agent_id, level=3, rubric_profile=NR_BC)
            for tendency in TENDENCY_RESPONSES:
                for level in range(1, 6):
                    size = tendency_pool_size(tendency, level, agent_id, context)
                    self.assertGreater(size, 0)
                    for index in range(size):
                        with self.subTest(agent=agent_id, tendency=tendency, level=level, index=index):
                            text = render_tendency_variant(tendency, level, index, context, agent_id)
                            self.assertTrue(text)
                            self.assertFalse(any(mark in text for mark in _BSIAR_HISTORY_MARKS), text)
                            self.assertFalse(any(mark in text for mark in _BSIAR_POWER_MARKS), text)

    def test_offline_e_levels_distinguish_mild_and_severe_impairment(self):
        mild = profile({"A": 1, "B": 0, "C": 0, "D": 2, "E": 2})
        none = profile({"A": 1, "B": 0, "C": 0, "D": 2, "E": 0})
        low = profile({"A": 1, "B": 0, "C": 0, "D": 2, "E": 1})
        mild_text = render_tendency_variant(
            "weak_protest", 3, context=build_preset_context("victim", 3, rubric_profile=mild),
            agent_id="victim",
        )
        self.assertIn("难集中注意力", mild_text)
        for rubric_profile in (none, low):
            text = render_tendency_variant(
                "weak_protest", 3, context=build_preset_context("victim", 3, rubric_profile=rubric_profile),
                agent_id="victim",
            )
            self.assertNotIn("集中注意力", text)
            self.assertNotIn("正常学习", text)

    def test_llm_prompt_level_uses_role_dimension_not_total_band(self):
        class RecordingClient:
            def __init__(self):
                self.calls = []

            def chat(self, messages, **kwargs):
                self.calls.append(messages)
                return "（声音很低）我现在只想安静一会儿。"

        scenario = {"id": "custom_mixed_prompt", "title": "混合画像", "description": "测试",
                    "rubric_profile": MIXED}
        for agent_id, expected in (("victim", "**冲突级别**：一般（2级）"),
                                   ("bully", "**冲突级别**：极其严重（5级）")):
            state = create_initial_state(level=5, scenario=scenario)
            state.speaking_queue = [agent_id]
            client = RecordingClient()
            _agent_logic(state, agent_id, client, use_llm=True)
            self.assertEqual(len(client.calls), 1)
            self.assertIn(expected, client.calls[0][0]["content"])

    def test_offline_victim_style_uses_d_while_attack_roles_use_a(self):
        mixed = profile({"A": 1, "B": 0, "C": 0, "D": 4, "E": 0})
        state = create_initial_state(level=5, scenario={
            "id": "custom_mixed", "title": "独立参数", "description": "测试",
            "rubric_profile": mixed,
        })
        self.assertEqual(_offline_level(state, "victim"), 5)
        self.assertEqual(_offline_level(state, "bully"), 2)
        self.assertEqual(_offline_level(state, "bystander_a"), 2)
        self.assertEqual(_offline_level(state, "bystander_b"), 2)


class BsiarPersistenceTests(unittest.TestCase):
    def test_legacy_database_migration_and_crud_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "data.db"
            conn = sqlite3.connect(db_path)
            conn.executescript("""
                CREATE TABLE user_scenarios (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT NOT NULL,
                    description TEXT NOT NULL, level INTEGER DEFAULT 2,
                    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
                );
                CREATE TABLE shared_scenarios (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL,
                    level INTEGER DEFAULT 2, created_by TEXT DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
                );
            """)
            conn.commit()
            conn.close()
            with patch.object(database, "DB_DIR", Path(tmp)), patch.object(database, "DB_PATH", db_path):
                database.init_db()
                database.init_db()
                user = database.create_user("bsiar_test", "password123")
                created = database.create_user_scenario(
                    user["id"], "custom_db", "数据库画像", "测试", level=5,
                    rubric_profile=HIGH,
                )
                self.assertEqual(created["rubric_profile"], HIGH)
                loaded = database.get_user_scenario(user["id"], "custom_db")
                self.assertEqual(loaded["rubric_profile"], HIGH)
                self.assertTrue(database.update_user_scenario(
                    user["id"], "custom_db", rubric_profile=LOW,
                ))
                self.assertEqual(database.get_user_scenario(user["id"], "custom_db")["rubric_profile"], LOW)
                shared = database.create_shared_scenario(
                    "custom_shared_db", "共享画像", "测试", level=5, rubric_profile=NR,
                )
                self.assertEqual(shared["rubric_profile"], NR)
                self.assertEqual(database.get_shared_scenario("custom_shared_db")["rubric_profile"], NR)

    def test_profile_validation_allows_draft_but_rejects_bad_types(self):
        self.assertTrue(validate_profile({"levels": {"A": 1}}))
        self.assertEqual(validate_profile(LOW), [])
        float_level = profile({"A": 1.0, "B": 0, "C": 0, "D": 0, "E": 0})
        self.assertTrue(any("不是 0–4 或 NR" in problem for problem in validate_profile(float_level)))
        self.assertTrue(any("behavior 必须是 dict" in problem
                            for problem in validate_profile({**LOW, "behavior": ["bully"]})))

    def test_participant_schema_migration_and_crud_on_legacy_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "data.db"
            conn = sqlite3.connect(db_path)
            conn.executescript("""
                CREATE TABLE user_participants (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL,
                    role_name TEXT DEFAULT '', created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
                );
                CREATE TABLE shared_participants (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, role_name TEXT DEFAULT '',
                    created_by TEXT DEFAULT '', created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
                );
            """)
            conn.commit()
            conn.close()
            with patch.object(database, "DB_DIR", Path(tmp)), patch.object(database, "DB_PATH", db_path):
                database.init_db()
                database.init_db()
                user = database.create_user("bsiar_participant_test", "password123")
                personality = {"traits": ["安静"], "speakingStyle": ["低声"]}
                database.create_user_participant(
                    user["id"], "custom_user_p", "测试角色", "受害者", "victim", personality,
                )
                database.create_shared_participant(
                    "custom_shared_p", "共享角色", "旁观者", "bystander_a", personality=personality,
                )
                self.assertEqual(database.get_user_participants(user["id"])[0]["personality"], personality)
                self.assertEqual(database.get_shared_participants()[0]["personality"], personality)

    def test_api_custom_scenario_reaches_runner_and_legacy_is_rejected(self):
        import importlib
        from fastapi.testclient import TestClient
        import session_manager

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "data.db"
            with patch.object(database, "DB_DIR", Path(tmp)), patch.object(database, "DB_PATH", db_path), \
                    patch.object(session_manager, "Path", lambda *args: Path(tmp) / "logs" / "sim_test"):
                app_module = importlib.import_module("app")
                client = TestClient(app_module.app)
                registered = client.post("/api/auth/register", json={
                    "username": "bsiar_api_test", "password": "password123",
                })
                self.assertEqual(registered.status_code, 200, registered.text)
                token = registered.json()["token"]
                headers = {"Authorization": f"Bearer {token}"}
                created = client.post("/api/scenarios", headers=headers, json={
                    "title": "API 自定义画像", "description": "测试", "level": 5,
                    "rubric_profile": HIGH,
                })
                self.assertEqual(created.status_code, 200, created.text)
                scenario_id = created.json()["scenario"]["id"]
                listed = client.get("/api/scenarios", headers=headers).json()["scenarios"]
                self.assertEqual(next(s for s in listed if s["id"] == scenario_id)["rubric_profile"], HIGH)
                started = client.post("/api/session", headers=headers, json={
                    "level": 5, "scenario_id": scenario_id, "use_llm": False,
                })
                self.assertEqual(started.status_code, 200, started.text)
                session = app_module.sessions[started.json()["session_id"]]
                self.assertEqual(session.runner.state.rubric_profile["levels"], HIGH["levels"])
                self.assertEqual(session.runner.state.power_imbalance, 1.0)
                first_round = client.post(
                    f"/api/session/{started.json()['session_id']}/run", headers=headers,
                )
                self.assertEqual(first_round.status_code, 200, first_round.text)
                self.assertTrue(first_round.json()["messages"])

                updated = client.put(f"/api/scenarios/{scenario_id}", headers=headers, json={
                    "title": "API 自定义画像", "description": "测试", "level": 1,
                    "rubric_profile": LOW,
                })
                self.assertEqual(updated.status_code, 200, updated.text)
                listed_after = client.get("/api/scenarios", headers=headers).json()["scenarios"]
                matches = [s for s in listed_after if s["id"] == scenario_id]
                self.assertEqual(len(matches), 1)
                self.assertEqual(matches[0]["rubric_profile"], LOW)

                invalid_float = client.post("/api/scenarios", headers=headers, json={
                    "title": "非法浮点等级", "description": "测试", "level": 2,
                    "rubric_profile": profile({"A": 1.0, "B": 0, "C": 0, "D": 0, "E": 0}),
                })
                self.assertEqual(invalid_float.status_code, 400, invalid_float.text)
                invalid_behavior = client.post("/api/scenarios", headers=headers, json={
                    "title": "非法行为声明", "description": "测试", "level": 2,
                    "rubric_profile": {**LOW, "behavior": ["bully"]},
                })
                self.assertEqual(invalid_behavior.status_code, 400, invalid_behavior.text)

                user_id = registered.json()["user"]["id"]
                database.create_user_scenario(user_id, "custom_legacy", "旧情景", "测试",
                                               level=2, rubric_profile=None)
                legacy = client.post("/api/session", headers=headers, json={
                    "level": 2, "scenario_id": "custom_legacy", "use_llm": False,
                })
                self.assertEqual(legacy.status_code, 400, legacy.text)
                self.assertIn("缺少 A–E 画像", legacy.json()["detail"])


if __name__ == "__main__":
    unittest.main()
