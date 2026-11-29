"""在试用服务上跑一条真实 LLM 会话，逐轮发指定干预，打印 轮次 / 干预评分 / 欺凌强度 / 频次。

用法：python e2e_trial.py <端口> <scenario_id> <level> <干预1> <干预2> ...
  - 账号用试用库里已有的探针账号；只在 5002/5003 试用库留记录，不碰正式库。
"""
import json
import os
import re
import sys
import urllib.request

PORT, SCENARIO, LEVEL, TEXTS = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4:]
assert PORT in ("5002", "5003"), "只允许打试用端口"
os.environ["NO_PROXY"] = "localhost,.localhost,127.0.0.1,127.0.0.0/8,::1"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
BASE = f"http://127.0.0.1:{PORT}"
DRIFT = re.compile(r"巷子|小巷|胡同|路口|路上|堵")


def call(path, data=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(data).encode("utf-8") if data is not None else b""
    req = urllib.request.Request(BASE + path, data=body, headers=headers, method="POST")
    return json.loads(opener.open(req, timeout=600).read().decode("utf-8"))


tok = call("/api/auth/login", {"username": "bsiar_trial_probe", "password": "trial-probe-2026"})
token = tok.get("access_token") or tok.get("token")
sess = call("/api/session", {"level": LEVEL, "scenario_id": SCENARIO, "use_llm": True}, token)
sid = sess.get("session_id") or sess.get("id")
print("session", sid)


def stat(d):
    s = d.get("status") or {}
    m = s.get("metrics") or d.get("metrics") or {}
    return s, m


for rnd, text in enumerate(TEXTS, 1):
    r = call(f"/api/session/{sid}/run", {}, token)
    s, m = stat(r)
    for msg in r.get("messages", []) or []:
        if msg.get("role") not in ("teacher", "system") and DRIFT.search(msg.get("content", "")):
            print(f"  [偏移] r{msg.get('round')} {msg.get('sender')}: {msg['content'][:120]}")
    print(f"r{rnd} 轮末 done={r.get('done')} reason={r.get('auto_end_reason')!r} "
          f"B={s.get('bullying_intensity', m.get('bullying_intensity'))} F={s.get('attack_frequency', m.get('attack_frequency'))}")
    if r.get("done"):
        break
    if rnd <= len(TEXTS):
        iv = call(f"/api/session/{sid}/intervene", {"content": text}, token)
        s2, m2 = stat(iv)
        print(f"   干预后 评分={iv.get('quality_score') or iv.get('score')} "
              f"B={s2.get('bullying_intensity', m2.get('bullying_intensity'))} "
              f"F={s2.get('attack_frequency', m2.get('attack_frequency'))} keys={list(iv)[:8]}")
        if iv.get("done"):
            break
print("status keys sample:", list(s)[:14])
