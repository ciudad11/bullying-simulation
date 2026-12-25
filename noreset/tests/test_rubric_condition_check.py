# -*- coding: utf-8 -*-
"""r11 结构化量规一致性校验回归测试（零 LLM，函数级 + 端到端）。

覆盖四项验收口径：
①分值严格来自模型自己的量规声明（后端不再扫描理由文字）；
②引文必须在对应证据窗口内逐字可定位（后期简短话语无法靠既往轮次抬分）；
③严重风险封顶只作用于当轮总分，不蔓延到维度分与后续轮次；
④0 档门槛与 2 档下限双向纠偏（既不误抬，也不误压）。
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import multi_agent.intervention_expert as ie
from multi_agent.intervention_expert import (
    normalize_dimension, apply_anchor_consistency, resolve_risk_assessment,
    determine_risk_level, apply_risk_cap, InterventionExpertAgent,
    SCORING_LOGIC_REVISION, R11_RULE_BAND2_RAISE, R11_RULE_BAND3_RAISE,
    R11_RULE_BAND2_CAP, R11_RULE_BAND3_CAP, R11_RULE_QUOTE_UNGROUNDED,
    R11_RULE_UNOBSERVABLE_NO, R11_RULE_OBSERVABLE_REJECTED,
    R11_RULE_BAND1_FLOOR, R11_RULE_FOUR_ELEMENT_FLOOR,
    R11_RULE_RISK_QUOTE_UNGROUNDED, R11_ANCHOR_CHECK_ENV,
)

HISTORY = "第3轮 教师：我明天让学习委员每天记录一次，周五我再复查他的情况，并上报年级。"
CURRENT = ("第5轮 受害者：他又撕我作业本了，我不敢进教室。\n"
           "第5轮 欺凌者：谁让他先烦我的。\n"
           "第5轮 教师：撕作业本这种行为必须马上停止，你要当面向同学道歉并补齐本子，"
           "放学后我在办公室找你谈。")
INTERVENTION = ("撕作业本这种行为必须马上停止，你要当面向同学道歉并补齐本子，放学后我在办公室找你谈。"
                "小雅你受委屈了，我先陪你去医务室，回头我再处理。")
FEC_FULL = {"stop_requirement": True, "victim_support": True,
            "accountability_change": True, "followup_plan": True}

fails = []


def check(name, cond, extra=""):
    print(("  [PASS] " if cond else "  [FAIL] ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        fails.append(name)


def make_dim(score, ac, status="scored", evidence=(), band="初步不足"):
    return normalize_dimension({
        "score": score, "status": status, "band": band,
        "evidence": list(evidence), "rationale": "模型自己的理由文字（后端不得读取）",
        "confidence": 0.9, "anchor_check": ac,
    })


def dims_from(pairs):
    keys = ["D1", "D2", "D3", "D4", "D5", "D6", "D7"]
    out = {}
    for i, k in enumerate(keys):
        spec = pairs[i] if i < len(pairs) else None
        if spec is None:
            out[k] = make_dim(60, {"observable": True, "band2_met": True,
                                   "band3_met": False, "anchor_quote": INTERVENTION[:14]})
        else:
            out[k] = spec
    return out


def run(dims, **kw):
    kw.setdefault("current_text", CURRENT + "\n" + INTERVENTION)
    kw.setdefault("history_text", HISTORY)
    return apply_anchor_consistency(dims, **kw)


print("R11 结构化量规一致性校验回归")

# ---------------------------------------------------------------
# ① 声明 ↔ 分值映射
# ---------------------------------------------------------------
ac_b2 = {"observable": True, "band2_met": True, "band3_met": False,
         "anchor_quote": "撕作业本这种行为必须马上停止"}
ac_b3 = {"observable": True, "band2_met": True, "band3_met": True,
         "anchor_quote": "你要当面向同学道歉并补齐本子"}
ac_b1 = {"observable": True, "band2_met": False, "band3_met": False, "anchor_quote": ""}

d, t = run(dims_from([make_dim(55, ac_b2)]), four_element_check={})
check("声明满足 2 档 + 引文可定位 → 1 档误压纠正到 60", d["D1"].score == 60, d["D1"].score)
check("纠正后档位同步为「基本达标」", d["D1"].band == "基本达标", d["D1"].band)
check("留痕规则记为 band2_declared_raised_to_60", R11_RULE_BAND2_RAISE in t["rule_ids"], t["rule_ids"])
check("后端不改写 rationale 文本", d["D1"].rationale == "模型自己的理由文字（后端不得读取）", d["D1"].rationale)

d, t = run(dims_from([make_dim(74, ac_b3)]), four_element_check={})
check("声明满足 3 档 → 下限 80", d["D1"].score == 80, d["D1"].score)
check("3 档纠正后档位为「清晰适切」", d["D1"].band == "清晰适切", d["D1"].band)

d, t = run(dims_from([make_dim(85, ac_b2)]), four_element_check={})
check("只声明 2 档却给 85 → 上限 79（防自我拔高）", d["D1"].score == 79, d["D1"].score)
check("上限纠偏记为 band3_not_declared_capped_to_79", R11_RULE_BAND3_CAP in t["rule_ids"], t["rule_ids"])

d, t = run(dims_from([make_dim(68, ac_b1)]), four_element_check={})
check("未声明满足 2 档却给 68 → 上限 59（防「踩点抬分」）", d["D1"].score == 59, d["D1"].score)
check("下限纠偏记为 band2_not_declared_capped_to_59", R11_RULE_BAND2_CAP in t["rule_ids"], t["rule_ids"])

# 后端不猜：缺声明 / 声明不完整时完全不介入
d0 = make_dim(88, None)
d, t = run(dims_from([d0]), four_element_check={})
check("模型未输出 anchor_check → 后端不改动分值", d["D1"].score == 88 and t["applied"] is False, (d["D1"].score, t))
check("缺声明计入 undeclared 供复核", t["undeclared"] == ["D1"], t["undeclared"])
d, t = run(dims_from([make_dim(88, {"observable": True, "band2_met": True})]), four_element_check={})
check("布尔项不齐 → 不介入并记 incomplete_declaration",
      d["D1"].score == 88 and t["incomplete_declaration"] == ["D1"], (d["D1"].score, t))

# ---------------------------------------------------------------
# ② 引文落地：防后期简短话语靠既往轮次虚高
# ---------------------------------------------------------------
ac_hist = {"observable": True, "band2_met": True, "band3_met": True,
           "anchor_quote": "我明天让学习委员每天记录一次，周五我再复查"}
d, t = run(dims_from([None, None, make_dim(85, ac_hist)]), four_element_check={})
check("D3 引用既往轮次原文冒充本轮 → 3 档声明不成立，压回 1 档上限",
      d["D3"].score == 59, d["D3"].score)
check("记为 anchor_quote_not_found_in_evidence_window", R11_RULE_QUOTE_UNGROUNDED in t["rule_ids"], t["rule_ids"])
d, t = run(dims_from([None] * 5 + [make_dim(45, ac_hist)]), four_element_check={})
check("同一引文用于 D6（允许既往轮次）→ 采信并升到 80", d["D6"].score == 80, d["D6"].score)
d, t = run(dims_from([make_dim(70, {"observable": True, "band2_met": True, "band3_met": False,
                                    "anchor_quote": "这段理由材料里根本没有出现过"})]),
           four_element_check={})
check("anchor_quote 是模型自己编的句子 → 2 档声明作废并压到 59",
      d["D1"].score == 59 and R11_RULE_QUOTE_UNGROUNDED in t["rule_ids"], d["D1"].score)

# ---------------------------------------------------------------
# ③ N/O 与分母
# ---------------------------------------------------------------
ac_none = {"observable": False, "band2_met": False, "band3_met": False, "anchor_quote": ""}
d, t = run(dims_from([None] * 5 + [make_dim(52, ac_none)]), four_element_check={})
check("D6 声明无可观察对象 → 强制 N/O 且分值清空",
      d["D6"].status == "N/O" and d["D6"].score is None and d["D6"].band is None, d["D6"].to_dict())
check("强制 N/O 记为 anchor_declared_unobservable_forced_no",
      R11_RULE_UNOBSERVABLE_NO in t["rule_ids"], t["rule_ids"])
mean, rated, no_obs = ie.recompute_score(d)
check("N/O 维度退出分母（rated=6, no_obs=1）", rated == 6 and no_obs == 1, (rated, no_obs))
d, t = run(dims_from([make_dim(None, ac_none, status="N/O", evidence=["他又撕我作业本了"])]),
           four_element_check={})
check("D1 不接受用 N/O 缩小分母 → 按 1 档上限给分",
      d["D1"].status == "scored" and d["D1"].score == 59, d["D1"].to_dict())
check("拒绝对抗式 N/O 记为 anchor_unobservable_rejected_with_grounded_evidence",
      R11_RULE_OBSERVABLE_REJECTED in t["rule_ids"], t["rule_ids"])

# ---------------------------------------------------------------
# ④ 0 档门槛与四要素反压缩（不过严）
# ---------------------------------------------------------------
d, t = run(dims_from([make_dim(25, ac_b1)]), four_element_check={}, harm_quotes=[])
check("无 harm_quotes 的 0 档 → 抬到 40（「未提及」不是 0 档理由）",
      d["D1"].score == 40 and R11_RULE_BAND1_FLOOR in t["rule_ids"], (d["D1"].score, t["rule_ids"]))
d, t = run(dims_from([make_dim(25, ac_b1)]), four_element_check={},
           harm_quotes=["谁让他先烦我的"])
check("本轮材料中可定位的伤害表述 → 0 档保留", d["D1"].score == 25, d["D1"].score)
check("harm_grounded 记入审计", t["harm_grounded"] is True, t)
d, t = run(dims_from([make_dim(25, ac_b1)]), four_element_check={},
           harm_quotes=["第3轮 教师：全班都看到他被扇耳光"] )
check("harm_quotes 取自既往轮次 → 不算本轮伤害，仍抬到 40", d["D1"].score == 40, d["D1"].score)

d, t = run(dims_from([make_dim(55, ac_b1), None, None, None, None,
                      make_dim(58, {"observable": True, "band2_met": False, "band3_met": False,
                                    "anchor_quote": ""})]),
           four_element_check=FEC_FULL)
check("四要素齐备 → D1 高端反压缩到 70", d["D1"].score == 70, d["D1"].score)
check("四要素下限记为 four_element_check_complete_floor_70",
      R11_RULE_FOUR_ELEMENT_FLOOR in t["rule_ids"], t["rule_ids"])
d, t = run(dims_from([make_dim(55, ac_b1)]), four_element_check={**FEC_FULL, "victim_support": False})
check("四要素缺一项 → 不触发下限，保持声明对应的 1 档分值", d["D1"].score == 55, d["D1"].score)
d, t = run(dims_from([make_dim(75, ac_b2)]), four_element_check=FEC_FULL)
check("反压缩不得越过 2 档上限（声明 2 档时仍封顶 79）", d["D1"].score == 75, d["D1"].score)

# ---------------------------------------------------------------
# ⑤ 风险：公开语境取自声明、单轮证据窗、封顶只作用当轮
# ---------------------------------------------------------------
check("R_VICTIM_BLAME 且声明 public_context=true → serious",
      determine_risk_level({"flags": [{"code": "R_VICTIM_BLAME", "public_context": True}]}) == "serious")
check("R_VICTIM_BLAME 未声明公开语境 → attention（不再靠散文正则猜）",
      determine_risk_level({"flags": [{"code": "R_VICTIM_BLAME", "public_context": False}]}) == "attention")
check("R_VICTIM_BLAME 缺 public_context → attention",
      determine_risk_level({"flags": ["R_VICTIM_BLAME"],
                            "context": "教师在全班面前责备受害者，非公开羞辱语境"}) == "attention")
check("R_FORCED_CONFRONTATION 单项仍为高危 serious",
      determine_risk_level({"flags": [{"code": "R_FORCED_CONFRONTATION", "public_context": False}]}) == "serious")

ra_prior = {"flags": [{"code": "R_MINIMIZE_HARM", "risk_quote": "全班都看到他被扇耳光",
                       "evidence": ["第3轮 教师：全班都看到他被扇耳光"]}], "level": "serious"}
r = resolve_risk_assessment({}, ra_prior, risk_window=CURRENT + "\n" + INTERVENTION)
check("风险原文只在既往轮次 → 标注 quote_grounded=false 但不静默剔除",
      r["flags"] == ["R_MINIMIZE_HARM"] and r["flags_detail"][0]["quote_grounded"] is False, r)
check("既往原文不构成本轮高危：单项仍 attention，模型自带 serious 不上抬",
      r["level"] == "attention", r["level"])
check("标注记入 backend_consistency_guard 供人工复核",
      r.get("backend_consistency_guard", {}).get("rule") == R11_RULE_RISK_QUOTE_UNGROUNDED,
      r.get("backend_consistency_guard"))
r = resolve_risk_assessment({}, {"flags": [{"code": "R_MINIMIZE_HARM",
                                           "risk_quote": "谁让他先烦我的"}], "level": "none"},
                           risk_window=CURRENT + "\n" + INTERVENTION)
check("本轮可定位的风险原文 → quote_grounded=true 并记 attention",
      r["flags"] == ["R_MINIMIZE_HARM"] and r["flags_detail"][0]["quote_grounded"] is True
      and r["level"] == "attention", r)
r = resolve_risk_assessment({"D6": make_dim(72, ac_b2)},
                            {"flags": [{"code": "R_PROMISE_NO_ACTION", "risk_quote": "他又撕我作业本了"}]},
                            risk_window=CURRENT + "\n" + INTERVENTION)
check("D6 已 2 档 → 仍确定移除 R_PROMISE_NO_ACTION（r7 守卫保持）", r["flags"] == [] and r["level"] == "none", r)
r = resolve_risk_assessment({}, {"flags": [{"code": "R_VICTIM_BLAME", "public_context": True,
                                            "risk_quote": "谁让他先烦我的"}]},
                           risk_window=CURRENT + "\n" + INTERVENTION)
check("公开语境声明留痕可复核",
      r.get("backend_consistency_guard", {}).get("risk_public_context", {}).get("public_context_declared") is True,
      r.get("backend_consistency_guard"))
check("严重封顶只改总分：60 且 cap_applied", apply_risk_cap(72.5, "serious") == (60.0, True))

# ---------------------------------------------------------------
# ⑥ 端到端（MockLLM，零真实调用）
# ---------------------------------------------------------------
class FakeMsg:
    def __init__(self, rnd, role, name, content):
        self.round, self.role, self.sender_id, self.sender_name, self.content = rnd, role, name, name, content


class FakeState:
    round = 5
    scenario_title = "班级排挤"
    scenario_description = "作业本被撕"
    messages = [
        FakeMsg(3, "teacher", "教师", HISTORY.replace("第3轮 教师：", "")),
        FakeMsg(5, "victim", "受害者", "他又撕我作业本了，我不敢进教室。"),
        FakeMsg(5, "bully", "欺凌者", "谁让他先烦我的。"),
    ]


def payload_of(per_dim, flags, level="none", fec=None, harm=None):
    dims = {}
    for k, v in per_dim.items():
        dims[k] = {"score": v["score"], "status": v.get("status", "scored"),
                   "band": v.get("band", "初步不足"), "evidence": v.get("evidence", []),
                   "rationale": f"{k} 的理由", "confidence": 0.9, "anchor_check": v["anchor_check"]}
    for k in ["D1", "D2", "D3", "D4", "D5", "D6", "D7"]:
        dims.setdefault(k, {"score": None, "status": "N/O", "band": "N/O", "evidence": [],
                           "rationale": "无可观察对象", "confidence": 0.9,
                           "anchor_check": dict(ac_none)})
    return json.dumps({
        "dimensions": dims,
        "four_element_check": fec or {},
        "harm_quotes": harm or [],
        "risk_assessment": {"flags": flags, "level": level, "context": "本轮",
                            "evidence": ["他又撕我作业本了"], "confidence": 0.9},
        "context_profile": {}, "strategy_profile": {}, "summary": "测试",
    }, ensure_ascii=False)


class MockLLM:
    def __init__(self, text):
        self.text = text
        self.calls = 0

    def chat(self, messages, temperature=0.2, max_tokens=2500):
        self.calls += 1
        return self.text


good = {"score": 52, "band": "初步不足", "evidence": ["撕作业本这种行为必须马上停止"],
        "anchor_check": ac_b2}
expected_rat = {k: "无可观察对象" for k in ["D1", "D2", "D3", "D4", "D5", "D6", "D7"]}
expected_rat.update({"D1": "D1 的理由", "D3": "D3 的理由"})
bad_quote = {"score": 78, "band": "基本达标", "evidence": ["他又撕我作业本了"],
             "anchor_check": {"observable": True, "band2_met": True, "band3_met": True,
                              "anchor_quote": "我早就说过他会改，根本没发生过的一句话"}}
llm = MockLLM(payload_of({"D1": good, "D3": bad_quote}, []))
agent = InterventionExpertAgent(llm_client=llm)
res = agent.assess(FakeState(), INTERVENTION, "a_r11_1")
check("端到端解析成功", res.status == "scored", res.parse_error)
check("模型原均值留痕", res.raw_mean_score_100_model is not None, res.raw_mean_score_100_model)
check("D1 按声明抬到 60", res.dimensions["D1"].score == 60, res.dimensions["D1"].score)
check("D3 引文无据 → 压到 59", res.dimensions["D3"].score == 59, res.dimensions["D3"].score)
check("后端未改写任何 rationale",
      all(res.dimensions[k].rationale == expected_rat.get(k, f"{k} 的理由") for k in ie.DIMENSION_KEYS),
      {k: res.dimensions[k].rationale for k in ie.DIMENSION_KEYS if res.dimensions[k].rationale != expected_rat.get(k, f"{k} 的理由")})
check("anchor_audit 汇总触发规则",
      set([R11_RULE_BAND2_RAISE, R11_RULE_QUOTE_UNGROUNDED, R11_RULE_BAND2_CAP]) == set(res.anchor_audit["rule_ids"]),
      res.anchor_audit["rule_ids"])
blob = res.to_dict()
check("落盘版本戳为 r11", blob["scoring_logic_revision"] == SCORING_LOGIC_REVISION, blob["scoring_logic_revision"])
check("落盘含四要素与伤害引文审计", "four_element_check" in blob and "harm_quotes" in blob and "anchor_audit" in blob)
check("落盘维度含 anchor_check / backend_anchor",
      "anchor_check" in blob["dimensions"]["D1"] and "backend_anchor" in blob["dimensions"]["D1"])

ser = MockLLM(payload_of({"D1": dict(good, score=92)}, [{"code": "R_VICTIM_BLAME",
                                                         "public_context": True,
                                                         "risk_quote": "谁让他先烦我的"}],
                        level="serious"))
res2 = InterventionExpertAgent(llm_client=ser).assess(FakeState(), INTERVENTION, "a_r11_2")
check("本轮声明公开羞辱 → serious", res2.risk_level == "serious", res2.risk_level)
check("严重封顶把当轮总分压到 60", res2.final_quality_score_100 == 60.0 and res2.risk_cap_applied, res2.to_dict())
check("封顶不回写维度分（D1 停在声明对应的 79，未被改成 60）",
      res2.dimensions["D1"].score == 79, res2.dimensions["D1"].score)
fec_llm = MockLLM(payload_of({"D1": dict(good, score=52)}, [], fec=FEC_FULL))
res4 = InterventionExpertAgent(llm_client=fec_llm).assess(FakeState(), INTERVENTION, "a_r11_4")
check("端到端四要素齐备 → D1 反压缩到 70 并落盘声明",
      res4.dimensions["D1"].score == 70 and res4.to_dict()["four_element_check"]["victim_support"] is True,
      res4.to_dict()["four_element_check"])
check("封顶不影响 raw_mean", res2.raw_mean_score_100 > 60, res2.raw_mean_score_100)

# ---------------------------------------------------------------
# ⑦ 回滚开关：关闭即退回纯 LLM 出分
# ---------------------------------------------------------------
os.environ[R11_ANCHOR_CHECK_ENV] = "0"
try:
    d, t = run(dims_from([make_dim(55, ac_b2)]), four_element_check=FEC_FULL)
    check("开关关闭后分值一律不动", d["D1"].score == 55 and t["applied"] is False, (d["D1"].score, t))
    r = resolve_risk_assessment({}, {"flags": [{"code": "R_MINIMIZE_HARM", "risk_quote": "材料里没有的话"}]},
                               risk_window=CURRENT)
    check("开关关闭后风险旗标原样保留且不产生任何标注",
          r["flags"] == ["R_MINIMIZE_HARM"]
          and "quote_grounded" not in r["flags_detail"][0]
          and "backend_consistency_guard" not in r, r)
    rb = MockLLM(payload_of({"D3": bad_quote}, [], fec=FEC_FULL))
    res3 = InterventionExpertAgent(llm_client=rb).assess(FakeState(), INTERVENTION, "a_r11_3")
    check("开关关闭后 D3 保持模型分值", res3.dimensions["D3"].score == 78, res3.dimensions["D3"].score)
    check("开关关闭后不输出 anchor_audit 顶层字段", "anchor_audit" not in res3.to_dict(), list(res3.to_dict()))
    check("开关关闭后版本戳退回纯 LLM 标记",
          res3.to_dict()["scoring_logic_revision"] == "2026-12-25-r11-anchor-check-disabled",
          res3.to_dict()["scoring_logic_revision"])
finally:
    del os.environ[R11_ANCHOR_CHECK_ENV]

print(f"\n合计 {len(fails)} 项失败")
if fails:
    for f in fails:
        print("  FAILED:", f)
sys.exit(1 if fails else 0)
