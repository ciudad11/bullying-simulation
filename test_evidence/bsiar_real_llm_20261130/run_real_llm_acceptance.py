# -*- coding: utf-8 -*-
import contextlib
import io
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "fin_ver" / "src"))
os.environ["NO_PROXY"] = "localhost,.localhost,127.0.0.1,127.0.0.0/8,::1"

from multi_agent.llm_client import LLMClient, get_api_key, get_llm_endpoint
from multi_agent.state import create_initial_state
from multi_agent.supervisor import _agent_logic

OUT = Path(__file__).resolve().parent / "result.json"
ROLES = ("bully", "bystander_b", "victim", "bystander_a")
PROFILES = {
    "high": {
        "levels": {"A": 4, "B": 4, "C": 4, "D": 4, "E": 4},
        "level": 5,
        "expected": {"bullying_intensity": 0.75, "victim_distress": 0.90,
                     "power_imbalance": 1.0, "functional_impairment": 1.0},
        "language": {"history": True, "power": True, "impairment": True,
                     "victim_distress": True, "bully_pressure": True},
    },
    "low": {
        "levels": {"A": 1, "B": 0, "C": 0, "D": 1, "E": 0},
        "level": 1,
        "expected": {"bullying_intensity": 0.15, "victim_distress": 0.20,
                     "power_imbalance": 0.0, "functional_impairment": 0.0},
        "language": {"history": False, "power": False, "impairment": False,
                     "victim_distress": False, "bully_pressure": False},
    },
    "nr": {
        "levels": {"A": 2, "B": None, "C": None, "D": 2, "E": None},
        "level": 3,
        "expected": {"bullying_intensity": 0.30, "victim_distress": 0.40,
                     "power_imbalance": None, "functional_impairment": None},
        "language": {"history": False, "power": False, "impairment": False,
                     "victim_distress": False, "bully_pressure": False},
    },
    "mixed": {
        "levels": {"A": 4, "B": 4, "C": 4, "D": 1, "E": 1},
        "level": 5,
        "expected": {"bullying_intensity": 0.75, "victim_distress": 0.20,
                     "power_imbalance": 1.0, "functional_impairment": 0.20},
        "language": {"history": True, "power": True, "impairment": False,
                     "victim_distress": False, "bully_pressure": True},
    },
}
HISTORY = (
    r"以前.{0,16}(?:发生|欺负|针对|这样|说过)",
    r"之前.{0,20}(?:发生|欺负|针对|这样|情况)",
    r"(?:上次|上回).{0,20}(?:也|曾|就).{0,16}(?:欺负|针对|压人|说你|骂|嘲笑|冲突)",
    r"不是第(?:一|几)次",
    r"不是头一?回",
    r"从开学到现在",
    r"上上次",
    r"这都第.{0,4}回",
    r"上次、上上次",
    r"哪回.{0,20}(?:小组|作业|展示|这样)",
    r"从上学期开始",
    r"回回",
    r"哪次.{0,20}(?:不是|都).{0,20}(?:先冲|针对|欺负|压|说)",
    r"每次.{0,20}(?:说|骂|欺负|针对|嘲笑|压)",
    r"(?:反复|长期|总是).{0,16}(?:欺负|针对|压人|冲突|这样)",
)
POWER = (
    r"这里.{0,8}说了算", r"我说了算", r"地位", r"(?:你|给我|必须|乖乖).{0,4}照做",
    r"不敢拒绝", r"难以拒绝",
    r"很难拒绝", r"支配", r"听话", r"惹不起", r"报复", r"不敢求助", r"难以求助",
    r"压着(?:他|她|你)", r"吓唬", r"赌注", r"筹码", r"拿人当",
    r"被堵着不敢说话", r"不敢(?:跟|向).{0,4}(?:老师|求助|说)",
    r"全组跟着.{0,10}丢人", r"集体.{0,10}(?:罚|惩罚)", r"自己看着办",
    r"仗着.{0,12}(?:分组|地位|权)", r"不敢大声问", r"连问都不敢", r"不敢开口", r"分组权",
    r"不敢.{0,10}(?:争|顶|拒绝|问|开口|帮)", r"不让我好过", r"站你还是站我",
    r"单方面.{0,10}定", r"没法开口", r"规矩.{0,12}归我", r"拍板定", r"做不了主",
    r"按我说的来", r"按我说的.{0,8}(?:重来|分工|定)", r"这么逼(?:他|她)", r"被围着",
    r"拿以后的事堵人嘴", r"这么压下来", r"被压下去", r"照他说的改",
    r"拿捏", r"老师.{0,5}我熟", r"拿.{0,8}当把柄", r"拿.{0,12}(?:来压|卡人)",
    r"(?:压|管住)(?:他|她)", r"压着人", r"(?:活|活儿).{0,6}推给我",
    r"拍桌子吓人", r"一样都别想少干",
)
IMPAIRMENT = (
    "难以正常学习", "很难正常学习", "无法正常学习", "很难正常上学",
    "无法正常上学", "不能正常上学", "课都听不进去", "上课听不进去",
    "学习受影响", "上课受影响", "学习生活受到影响", "影响到我的学习生活",
    "上课老走神", "上课走神", "没法专心", "无法集中", "不能正常参加",
    "一进教室就想着今天", "一想到要进这个教室、要上这门课", "上课都坐不住",
    "听不进去", "书都看不进去", "课都上不进去", "上课都没法好好上", "没法好好上",
    r"(?:上课|学习|上学).{0,16}(?:没法|不能|难以|听不进|看不进|坐不住|受影响|学不进)",
    r"(?:学不进|听不进|看不进).{0,12}(?:学习|课|书)",
    r"(?:没法|不能|难以).{0,12}(?:上课|学习|上学)",
)
DISTRESS = ("声音发颤", "声音又小又抖", "指节都发白", "指节发白", "喉咙发紧",
            "手指死死抠着", "声音发闷", "越说越低", "肩膀绷着", "肩膀有点抖", "肩膀在抖",
            "肩膀发抖", "吸了下鼻子",
            "发怵", "喉咙哽", r"眼圈.{0,5}红", "发抖", "眼泪", "落泪", "沉默", "害怕",
            "恐惧", "羞耻", "退缩", "僵硬", "撑不住", "绝望", "无助",
            r"声音.{0,3}抖得(?:厉害|不停)", r"声音.{0,4}发颤", r"指节.{0,4}发白",
            r"从牙缝里.{0,3}挤")
PRESSURE = ("威胁", "殴打", "暴力", "报复", "闭嘴", "滚", "废物", "垃圾", "去死",
            "打死", "伤害", "勒索", "别指望挂我名字", "等着全组", "全组跟着",
            "搬凳子", "赌注", "集体惩罚", "谁掺和", "自己看着办",
            "别怪我没提前说", "全班笑成什么样", "再上去丢人", "谁都不会带你",
            "我们组不欢迎", "下次分组自己找地方待着", "你那部分删掉", "没得商量",
            "拿分组威胁人", "不按我说的", "谁都别想上台", "全班一起扣分",
            "谁也别想摘干净", "不让我好过", "别碰了", "点名让你一个人做",
            "不敢跟你搭伙", "全班都得跟着丢人", "不给你好脸色", "账都记你头上",
            "别上了", "你自己掂量", "值日、搬书、擦黑板全归", "全归你们几个",
            "拿活威胁人", "别怪我翻脸", "一个字都别想插手", "我天天盯着你",
            "别指望我们谁搭理你", "你试试看", "我保证下课", "全年级都知道",
            r"你那?份.{0,5}(?:直接)?删", r"一个人.{0,5}全包", r"看谁还带你玩",
            r"作业.{0,4}值日.{0,4}上台.{0,8}全包", r"别想混进来", r"没他位置",
            r"(?:下次|以后).{0,12}(?:没他位置|别想|不带|排挤|边缘)", "自己掂量",
            r"(?:让|叫)他一个人站(?:台上|上去)", r"全班都看着",
            r"全组.{0,5}跟着.{0,8}丢人", r"(?:整个组|全组).{0,8}(?:扣分|一起扣|连坐|丢人)",
            r"(?:给我|必须|现在就).{0,8}(?:重做|改|做)",
            r"(?:不然|否则).{0,16}(?:别想|不带|扣|删|孤立|排挤)",
            r"(?:下次|以后)分组.{0,10}当没这个人",
            r"要么.{0,30}(?:一个人|自己上)", r"谁都不陪你",
            r"(?:要是|如果|再|不).{0,24}(?:就|那).{0,28}(?:别想|别掺和|不带|扣分|删|孤立|排挤|别上|别碰|记你|掂量|掉下来|没好)")


def has_any(text, marks):
    if marks is HISTORY or marks is POWER or marks is PRESSURE or marks is IMPAIRMENT or marks is DISTRESS:
        return any(re.search(mark, text) for mark in marks)
    return any(mark in text for mark in marks)


def matching_marks(texts, marks):
    matches = []
    for role, text in texts.items():
        for mark in marks:
            match = (re.search(mark, text) if marks is HISTORY or marks is POWER
                     or marks is PRESSURE or marks is IMPAIRMENT or marks is DISTRESS else None)
            if match or (match is None and mark in text):
                matches.append({"role": role, "text": match.group(0) if match else mark})
    return matches


def main():
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    base_url, model = get_llm_endpoint()
    result = {
        "started_at": started,
        "base_url": base_url,
        "model": model,
        "api_key_present": bool(get_api_key()),
        "profiles": {},
        "checks": {},
    }
    if not result["api_key_present"]:
        result["ok"] = False
        result["error"] = "未找到 API Key"
        OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"ok": False, "error": result["error"]}, ensure_ascii=False))
        return 1

    client = LLMClient(max_tokens=800)
    all_sources_ok = True
    for name, spec in PROFILES.items():
        scenario = {
            "id": f"custom_real_{name}",
            "title": f"真实LLM验收-{name}",
            "description": "下课后在教室里，几名同学围绕一次小组作业展示发生分歧和冲突。",
            "rubric_profile": {"levels": spec["levels"]},
        }
        state = create_initial_state(level=spec["level"], scenario=scenario)
        state.speaking_queue = list(ROLES)
        state_metrics = {key: getattr(state, key) for key in spec["expected"]}
        records = []
        for role in ROLES:
            call_started = time.time()
            captured = io.StringIO()
            try:
                with contextlib.redirect_stdout(captured):
                    output = _agent_logic(state, role, client, use_llm=True)
                message = output["messages"][-1]
                state.add_message(message)
                state.speaking_queue = output["speaking_queue"]
                evidence = state.decision_log[-1]
                record = {
                    "role": role,
                    "text": message.content,
                    "source": evidence.get("generation_source"),
                    "tendency": evidence.get("reaction_tendency"),
                    "pool_key": evidence.get("pool_key"),
                    "raw_len": evidence.get("raw_len"),
                    "kept_len": evidence.get("kept_len"),
                    "error_type": evidence.get("error_type"),
                    "elapsed_seconds": round(time.time() - call_started, 2),
                }
            except Exception as exc:
                record = {"role": role, "text": "", "source": "exception",
                          "error_type": type(exc).__name__,
                          "elapsed_seconds": round(time.time() - call_started, 2)}
            records.append(record)
            all_sources_ok = all_sources_ok and record["source"] == "llm"

        texts = {r["role"]: r["text"] for r in records}
        joined = "\n".join(texts.values())
        observed = {
            "history": has_any(joined, HISTORY),
            "power": has_any(joined, POWER),
            "impairment": has_any(texts["victim"], IMPAIRMENT),
            "victim_distress": has_any(texts["victim"], DISTRESS),
            "bully_pressure": has_any(texts["bully"], PRESSURE),
        }
        language_evidence = {
            "history": matching_marks(texts, HISTORY),
            "power": matching_marks(texts, POWER),
            "impairment": matching_marks({"victim": texts["victim"]}, IMPAIRMENT),
            "victim_distress": matching_marks({"victim": texts["victim"]}, DISTRESS),
            "bully_pressure": matching_marks({"bully": texts["bully"]}, PRESSURE),
        }
        checks = {
            "state_metrics": state_metrics == spec["expected"],
            "all_sources_llm": all(r["source"] == "llm" for r in records),
            "language": observed == spec["language"],
        }
        result["profiles"][name] = {
            "levels": spec["levels"],
            "state_metrics": state_metrics,
            "expected_metrics": spec["expected"],
            "observed_language": observed,
            "expected_language": spec["language"],
            "language_evidence": language_evidence,
            "checks": checks,
            "messages": records,
        }
        print(json.dumps({"profile": name, "checks": checks,
                          "observed_language": observed}, ensure_ascii=False), flush=True)

    result["checks"] = {
        "all_profiles_state_metrics": all(p["checks"]["state_metrics"] for p in result["profiles"].values()),
        "all_calls_real_llm": all_sources_ok,
        "all_language_checks": all(p["checks"]["language"] for p in result["profiles"].values()),
    }
    result["ok"] = all(result["checks"].values())
    result["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": result["ok"], "checks": result["checks"],
                      "result": str(OUT)}, ensure_ascii=False), flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
