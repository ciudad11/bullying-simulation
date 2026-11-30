"""量规画像与行为约束（BSIAR V1.1 / BRR-1.0）单元测试。

  R  量规记分：分值表、强度分级、NR 不出总分、高风险维度
  P  预设情景画像与 web/app.py `_scenarios` 的 id / 标题 / 难度档一致
  C  行为约束：A 级严重度上限、两个人物设定、只约束倾向不动发言资格
  F  「高风险 ⇒ 强制升级」只在有画像的情景取消
  I  接线：supervisor 的决策证据记录约束说明

无网络、无密钥读取、无真实 LLM、无用户 DB/日志写入。
运行：python -B tests/test_behavior_rules.py [-v]
"""
import io
import socket
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_role_decision_integration import _load_scenarios, msg, state_for  # noqa: E402

from multi_agent.agents import AgentDecision, create_agent  # noqa: E402
from multi_agent.behavior_constraints import (apply_behavior_constraints, cancels_forced_escalation)  # noqa: E402
from multi_agent.graph_builder import StepRunner, set_llm_client  # noqa: E402
from multi_agent.rubric_profile import (DIMENSIONS, DIMENSION_MAX, PRESET_RUBRIC_PROFILES,  # noqa: E402
                                        PROFILE_SOURCE_AUTHORED, PROFILE_SOURCE_LEGACY,
                                        RUBRIC_VERSION, band_of, behavior_mode, is_high_risk,
                                        level_score, resolve_profile, summarize, total_score,
                                        validate_profile)

ATTACK = [msg("bully")]
SUPPORT = [msg("teacher")]
ATTACK_TENDENCIES = ("escalate_severe", "instigate_exclusion", "provoke", "low_intensity_taunt")


def decision(tendency, should_speak=True):
    return AgentDecision(should_speak=should_speak, response="", reasoning="原始理由",
                         confidence=.4, reaction_tendency=tendency)


def preset_state(scenario, **values):
    return state_for(values.pop("messages", []), scenario_id=scenario["id"],
                     scenario_title=scenario["title"], **values)


class RubricScoringTests(unittest.TestCase):
    def test_r1_score_table_and_full_marks(self):
        self.assertEqual([level_score(d, 4) for d in DIMENSIONS],
                         [25, 15, 15, 25, 20])
        self.assertEqual([level_score(d, lv) for lv, d in zip((0, 1, 2, 3, 4), "AAAAA")],
                         [0, 6, 12, 19, 25])
        self.assertEqual([level_score(d, lv) for lv, d in zip((0, 1, 2, 3, 4), "DDDDD")],
                         [0, 6, 13, 19, 25])
        self.assertEqual([level_score(d, lv) for lv, d in zip((0, 1, 2, 3, 4), "EEEEE")],
                         [0, 5, 10, 15, 20])
        self.assertEqual([level_score(d, 4) for d in "BC"], [15, 15])
        self.assertEqual(sum(DIMENSION_MAX.values()), 100)
        for bad in (None, 5, -1, "x"):
            self.assertIsNone(level_score("A", bad))
        self.assertIsNone(level_score("F", 3))

    def test_r2_bands_and_nr_total(self):
        for total, roman in ((0, "Ⅰ"), (19, "Ⅰ"), (20, "Ⅱ"), (39, "Ⅱ"), (40, "Ⅲ"), (59, "Ⅲ"),
                             (60, "Ⅳ"), (79, "Ⅳ"), (80, "Ⅴ"), (100, "Ⅴ")):
            self.assertEqual(band_of(total)["band"], roman, total)
        self.assertIsNone(band_of(-1))
        self.assertIsNone(band_of(101))
        self.assertIsNone(band_of(None))
        full = {"A": 4, "B": 4, "C": 4, "D": 4, "E": 4}
        self.assertEqual(total_score(full), 100)
        self.assertIsNone(total_score({**full, "B": None}), "任一维度 NR 不生成总分")
        self.assertIsNone(total_score({**full, "B": "NR"}))
        self.assertEqual(total_score({"A": 1, "B": 0, "C": 1, "D": 1, "E": 0}), 16)

    def test_r3_high_risk_and_summary(self):
        self.assertTrue(is_high_risk({"A": 4, "B": 0, "C": 0, "D": 0, "E": 0}))
        self.assertTrue(is_high_risk({"A": 0, "B": 0, "C": 0, "D": 4, "E": 0}))
        self.assertTrue(is_high_risk({"A": 0, "B": 0, "C": 0, "D": 0, "E": 4}))
        self.assertFalse(is_high_risk({"A": 3, "B": 4, "C": 4, "D": 3, "E": 3}))
        out = summarize({"A": 3, "B": None, "C": 4, "D": 4, "E": 3}, "符合欺凌特征")
        self.assertEqual(sorted(out["dimensions"]), sorted(DIMENSIONS))
        self.assertEqual(out["nr_dimensions"], ["B"])
        self.assertIsNone(out["total"])
        self.assertIsNone(out["band"])
        self.assertTrue(out["high_risk"])
        self.assertEqual((out["rubric_version"], out["attribution"]), (RUBRIC_VERSION, "符合欺凌特征"))
        out = summarize({"A": 1, "B": 0, "C": 1, "D": 1, "E": 0})
        self.assertEqual((out["total"], out["band"], out["band_name"], out["high_risk"]),
                         (16, "Ⅰ", "极低强度", False))

    def test_r4_validate_profile(self):
        good = {"levels": {"A": 1, "B": None, "C": 1, "D": 1, "E": 0}}
        self.assertEqual(validate_profile(good), [])
        self.assertEqual(validate_profile({**good, "levels": {"A": 1, "B": 0, "C": 1, "D": 1}}),
                         ["levels 必须恰好包含 A–E 五个维度"])
        self.assertTrue(validate_profile({**good, "levels": {"A": 5, "B": 0, "C": 1, "D": 1, "E": 0}}))
        self.assertTrue(validate_profile({**good, "attribution": "完全是欺凌"}))
        self.assertTrue(validate_profile({**good, "behavior": {"victim": "covert_instigator"}}))
        self.assertTrue(validate_profile({**good, "behavior": {"teacher": "covert_instigator"}}))


class PresetProfileTests(unittest.TestCase):
    expected_levels = {
        "scenario_1": {"A": 1, "B": 0, "C": 1, "D": 1, "E": 0},
        "scenario_2": {"A": 2, "B": 1, "C": 2, "D": 2, "E": 1},
        "scenario_3": {"A": 2, "B": 2, "C": 2, "D": 1, "E": 0},
        "scenario_4": {"A": 3, "B": 3, "C": 1, "D": 2, "E": 2},
        "scenario_5": {"A": 2, "B": 1, "C": 2, "D": 2, "E": 2},
        "scenario_6": {"A": 3, "B": 3, "C": 3, "D": 3, "E": 2},
    }

    @classmethod
    def setUpClass(cls):
        cls.scenarios = _load_scenarios()

    def test_p1_presets_match_scenario_registry(self):
        by_id = {sc["id"]: sc for sc in self.scenarios}
        self.assertEqual(sorted(by_id), sorted(PRESET_RUBRIC_PROFILES), "预设情景增删后画像必须同步")
        for sid, profile in PRESET_RUBRIC_PROFILES.items():
            with self.subTest(scenario=sid):
                sc = by_id[sid]
                self.assertEqual(profile["title"], sc["title"])
                self.assertEqual(validate_profile(profile), [])
                by_title = resolve_profile(scenario_title=sc["title"])
                self.assertEqual((by_title["levels"], by_title["source"]),
                                 (profile["levels"], PROFILE_SOURCE_AUTHORED))
                self.assertEqual(resolve_profile(scenario_id=sid)["levels"], profile["levels"])
                if sid in self.expected_levels:
                    self.assertEqual(profile["levels"], self.expected_levels[sid])
                self.assertIsNotNone(total_score(profile["levels"]))
                self.assertEqual(behavior_mode(resolve_profile(scenario_id=sid), "bully"),
                                 (profile.get("behavior") or {}).get("bully"))

    def test_p2_first_three_profiles_use_explicit_zero_not_nr(self):
        for sid in ("scenario_1", "scenario_2", "scenario_3"):
            with self.subTest(scenario=sid):
                levels = PRESET_RUBRIC_PROFILES[sid]["levels"]
                self.assertEqual(levels, self.expected_levels[sid])
                self.assertFalse(any(levels.get(d) is None for d in DIMENSIONS))
                self.assertIsNotNone(total_score(levels))

    def test_p3_unknown_or_custom_scenario_has_no_profile(self):
        self.assertIsNone(resolve_profile())
        self.assertIsNone(resolve_profile(scenario_id="scenario_99", scenario_title="自定义情景"))
        self.assertEqual(behavior_mode(None, "victim"), None)
        own = {"id": "custom_1", "title": "原创情景",
               "rubric_profile": {"levels": {"A": 2, "B": 0, "C": 0, "D": 2, "E": None}}}
        hit = resolve_profile(scenario=own)
        self.assertEqual((hit["source"], hit["scenario_id"], hit["levels"]["A"]),
                         (PROFILE_SOURCE_AUTHORED, "custom_1", 2))
        bad = {**own, "rubric_profile": {"levels": {"A": 9}}}
        self.assertIsNone(resolve_profile(scenario=bad), "非法画像不生效")


class BehaviorConstraintTests(unittest.TestCase):
    def setUp(self):
        self.network = patch.object(socket.socket, "connect",
                                    side_effect=AssertionError("network forbidden")).start()
        self.real_chat = patch("multi_agent.llm_client.LLMClient.chat",
                               side_effect=AssertionError("real LLM forbidden")).start()
        self.key = patch("multi_agent.graph_builder.get_api_key",
                         side_effect=AssertionError("key lookup forbidden")).start()
        self.random = patch("random.random", return_value=0.0).start()
        self.output = patch("sys.stdout", new_callable=io.StringIO).start()
        self.addCleanup(patch.stopall)
        self.addCleanup(set_llm_client, None)
        self.scenarios = {sc["id"]: sc for sc in _load_scenarios()}

    def tearDown(self):
        self.network.assert_not_called()
        self.real_chat.assert_not_called()
        self.key.assert_not_called()

    def apply(self, sid, role, tendency, **values):
        state = preset_state(self.scenarios[sid], **values)
        return apply_behavior_constraints(decision(tendency), state, role)

    def test_c1_severity_ceiling_per_scenario(self):
        low = {"escalate_severe": "provoke", "instigate_exclusion": "low_intensity_taunt",
               "provoke": "provoke", "low_intensity_taunt": "low_intensity_taunt"}
        mid = {"escalate_severe": "provoke", "instigate_exclusion": "instigate_exclusion",
               "provoke": "provoke", "low_intensity_taunt": "low_intensity_taunt"}
        expected = {"scenario_1": low, "scenario_2": mid, "scenario_3": mid, "scenario_5": mid,
                    "scenario_4": {t: t for t in ATTACK_TENDENCIES},
                    "scenario_7": {t: t for t in ATTACK_TENDENCIES},
                    "scenario_8": {t: t for t in ATTACK_TENDENCIES}}
        for sid, table in expected.items():
            for tendency, outcome in table.items():
                with self.subTest(scenario=sid, tendency=tendency):
                    final, note = self.apply(sid, "bully", tendency)
                    self.assertEqual(final.reaction_tendency, outcome)
                    self.assertEqual(note["applied"], outcome != tendency)
                    self.assertEqual(final.should_speak, True)
                    self.assertEqual(final.confidence, .4)
                    if outcome != tendency:
                        self.assertEqual(note["rule_id"], "R1_SEVERITY_CEILING")
                        self.assertIn(f"行为严重度上限 A={PRESET_RUBRIC_PROFILES[sid]['levels']['A']} 级",
                                      final.reasoning)
                    else:
                        self.assertTrue(final.reasoning.startswith("原始理由"))

    def test_c1_non_attack_tendencies_untouched(self):
        for sid in self.scenarios:
            for tendency in ("apologize", "back_off"):
                final, note = self.apply(sid, "bully", tendency)
                self.assertEqual((final.reaction_tendency, note["applied"]), (tendency, False))

    def test_c2_s6_bully_is_covert_instigator(self):
        for tendency in ("provoke", "escalate_severe"):
            final, note = self.apply("scenario_6", "bully", tendency)
            self.assertEqual(final.reaction_tendency, "instigate_exclusion")
            self.assertEqual(note["rule_id"], "R2_COVERT_INSTIGATOR")
            self.assertIn("情景人物设定（covert_instigator）", final.reasoning)
        final, note = self.apply("scenario_6", "bully", "low_intensity_taunt")
        self.assertEqual((final.reaction_tendency, note["applied"]), ("low_intensity_taunt", False))

    def test_c2_s8_victim_refuses_pushback(self):
        for tendency in ("withdraw_cry", "withdraw", "seek_help", "weak_protest"):
            with self.subTest(tendency=tendency):
                final, note = self.apply("scenario_8", "victim", tendency)
                self.assertEqual(final.reaction_tendency, "refuse_pushback")
                self.assertEqual(note["rule_id"], "R3_REFUSE_PUSHBACK")
        for tendency in ("silence_fear", "respond", "respond_cautious", "thank_relieved",
                         "thank_worried", "endure_quietly"):
            final, note = self.apply("scenario_8", "victim", tendency)
            self.assertEqual((final.reaction_tendency, note["applied"]), (tendency, False))
        for sid in self.scenarios:
            if sid != "scenario_8":
                final, note = self.apply(sid, "victim", "withdraw_cry")
                self.assertEqual((final.reaction_tendency, note["applied"]), ("withdraw_cry", False))
        # 两个旁观者不受 bully / victim 专属设定影响
        for role in ("bystander_a", "bystander_b"):
            final, note = self.apply("scenario_6", role, "follow_majority")
            self.assertEqual((final.reaction_tendency, note["applied"]), ("follow_majority", False))

    def test_c3_no_profile_is_legacy_and_untouched(self):
        cases = [("", ""), ("自定义情景", ""),
                (PRESET_RUBRIC_PROFILES["scenario_6"]["title"] + "（副本）", "custom_7")]
        for title, sid in cases:
            for role, tendency in (("bully", "escalate_severe"), ("victim", "withdraw_cry")):
                state = state_for(ATTACK, scenario_title=title, scenario_id=sid)
                final, note = apply_behavior_constraints(decision(tendency), state, role)
                self.assertEqual(final.__dict__, decision(tendency).__dict__)
                self.assertEqual(note, {"applied": False, "source": PROFILE_SOURCE_LEGACY})

    def test_c4_config_overrides_rules(self):
        state = preset_state(self.scenarios["scenario_4"], config={
            "behavior_rules": {"severity_ceiling": {"escalate_severe": 2},
                                "covert_instigator_replaces": ["escalate_severe"]}})
        final, note = apply_behavior_constraints(decision("escalate_severe"), state, "bully")
        self.assertEqual(final.reaction_tendency, "escalate_severe")
        state = preset_state(self.scenarios["scenario_6"], config={
            "behavior_rules": {"covert_instigator_replaces": ["escalate_severe"]}})
        final, note = apply_behavior_constraints(decision("provoke"), state, "bully")
        self.assertEqual(final.reaction_tendency, "provoke")
        state = preset_state(self.scenarios["scenario_8"], config={
            "behavior_rules": {"refuse_pushback_replaces": ["withdraw"]}})
        final, note = apply_behavior_constraints(decision("withdraw_cry"), state, "victim")
        self.assertEqual(final.reaction_tendency, "withdraw_cry")
        # yaml 里声明的规则与模块缺省一致
        import yaml
        cfg = yaml.safe_load((ROOT / "config" / "orchestrator.yaml").read_text(encoding="utf-8"))
        self.assertEqual(cfg["behavior_rules"]["severity_ceiling"]["escalate_severe"], 3)
        self.assertEqual(cfg["behavior_rules"]["cancel_forced_escalation"], True)
        self.assertEqual(cfg["behavior_rules"]["refuse_pushback_replaces"],
                         ["withdraw_cry", "withdraw", "seek_help", "weak_protest"])

    def test_f1_forced_escalation_cancelled_only_with_profile(self):
        values = {"last_intervention_risk_level": "serious", "bullying_intensity": .2}
        for title, sid, expected in (("自定义情景", "", "escalate_severe"),
                                     (self.scenarios["scenario_8"]["title"], "scenario_8", "apologize"),
                                     (self.scenarios["scenario_7"]["title"], "scenario_7", "apologize")):
            with self.subTest(scenario=sid or "legacy"):
                state = state_for(SUPPORT, scenario_title=title, scenario_id=sid, **values)
                final, note = apply_behavior_constraints(
                    create_agent("bully").decide(state), state, "bully")
                self.assertEqual(final.reaction_tendency, expected)
        state = state_for(SUPPORT, scenario_title="自定义情景", scenario_id="")
        self.assertFalse(cancels_forced_escalation(state))
        # 配置显式关掉取消开关：有画像的情景也恢复强制升级
        state = preset_state(self.scenarios["scenario_8"], messages=SUPPORT,
                            config={"behavior_rules": {"cancel_forced_escalation": False}}, **values)
        self.assertFalse(cancels_forced_escalation(state))
        final, _ = apply_behavior_constraints(create_agent("bully").decide(state), state, "bully")
        self.assertEqual(final.reaction_tendency, "escalate_severe")

    def test_i1_supervisor_records_constraint_evidence(self):
        state = preset_state(self.scenarios["scenario_8"], messages=ATTACK,
                             victim_distress=.8, retaliation_risk=0.0)
        state.speaking_queue = ["victim"]
        StepRunner(state, None, use_llm=False)._process_speaking_queue()
        ev = state.decision_log[0]
        self.assertEqual(ev["reaction_tendency"], "refuse_pushback")
        self.assertEqual(ev["generation_source"], "preset_offline")
        self.assertEqual(ev["behavior_constraint"]["rule_id"], "R3_REFUSE_PUSHBACK")
        self.assertEqual((ev["behavior_constraint"]["from"], ev["behavior_constraint"]["applied"]),
                         ("withdraw_cry", True))
        state = state_for(ATTACK, scenario_title="自定义情景", victim_distress=.8)
        state.speaking_queue = ["victim"]
        StepRunner(state, None, use_llm=False)._process_speaking_queue()
        ev = state.decision_log[0]
        self.assertEqual(ev["reaction_tendency"], "withdraw_cry")
        self.assertEqual(ev["behavior_constraint"], {"applied": False, "source": PROFILE_SOURCE_LEGACY})

    def test_i2_instigating_exclusion_counts_as_an_attack(self):
        from multi_agent.agents import is_bully_attack_message, is_bully_cooldown_message
        m = msg("bully", tendency="instigate_exclusion")
        self.assertTrue(is_bully_attack_message(m))
        self.assertTrue(is_bully_cooldown_message(m))
        # s6：上一轮暗中推动排挤之后，这一轮照旧进入「刚攻击过」的收敛分支
        state = preset_state(self.scenarios["scenario_6"], messages=[m])
        final, note = apply_behavior_constraints(create_agent("bully").decide(state), state, "bully")
        self.assertEqual((final.reaction_tendency, note["applied"]), ("low_intensity_taunt", False))


class WorryStaysInSceneTests(unittest.TestCase):
    """受害者不该因为老师一句「以后他再难为你」就设想出别的时间地点的更重情形。"""

    def setUp(self):
        from multi_agent import prompts
        self.pr = prompts
        self.scenarios = {sc["id"]: sc for sc in _load_scenarios()}

    def test_victim_block_keeps_worry_on_present_scene(self):
        for sid in ("scenario_1", "scenario_3", "scenario_6", "scenario_8"):
            block = self.pr.build_behavior_block("victim", self.scenarios[sid]["title"])
            self.assertIn("你的担心只落在眼前这件事上", block, sid)
            self.assertIn("超出上面上限的情形", block, sid)

    def test_worry_line_only_for_victim(self):
        title = self.scenarios["scenario_3"]["title"]
        for role in ("bully", "bystander_a", "bystander_b"):
            self.assertNotIn("你的担心只落在眼前这件事上",
                             self.pr.build_behavior_block(role, title), role)
        self.assertEqual(self.pr.build_behavior_block("victim", "自定义情景"), "")

    def test_thank_worried_label_does_not_seed_retaliation(self):
        label = self.pr.TENDENCY_LABEL_CN["thank_worried"]
        self.assertNotIn("报复", label)
        self.assertIn("道谢", label)


if __name__ == "__main__":
    unittest.main()
