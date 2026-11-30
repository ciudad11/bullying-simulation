# -*- coding: utf-8 -*-
import atexit
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHOTS = HERE / "shots"
SHOTS.mkdir(exist_ok=True)
sys.path.insert(0, str(Path(r"D:/bully_simulation_pack_v2_20260713/test_evidence/frontend_persona_fix_20261114")))
from cdp_client import CDP  # noqa: E402

BASE = "http://127.0.0.1:5128/"
EDGE = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
CDP_PORT = 9370
TITLE = "BSIAR 全维度离线验收 20261130"
RESULT = {"started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "base": BASE, "checks": []}
PROCS = []


def check(name, ok, detail=""):
    RESULT["checks"].append({"name": name, "ok": bool(ok), "detail": str(detail)[:1200]})
    print(("PASS " if ok else "FAIL ") + name + " | " + str(detail)[:400], flush=True)


def state_level_5(ws):
    return ws.js("state.level === 5")


def denorm(value):
    if isinstance(value, str):
        try:
            return value.encode("utf-16", "surrogatepass").decode("utf-16")
        except Exception:
            return value
    if isinstance(value, list):
        return [denorm(v) for v in value]
    if isinstance(value, dict):
        return {k: denorm(v) for k, v in value.items()}
    return value


atexit.register(lambda: [p.terminate() for p in PROCS if p.poll() is None])
profile = HERE / ("edge_profile_%d" % CDP_PORT)
profile.mkdir(exist_ok=True)
edge = subprocess.Popen(
    [EDGE, "--headless=new", "--remote-debugging-port=%d" % CDP_PORT,
     "--remote-allow-origins=*", "--remote-debugging-address=127.0.0.1",
     "--user-data-dir=%s" % profile, "--no-first-run", "--no-default-browser-check",
     "--disable-gpu", "--no-sandbox",
     "--proxy-server=http=127.0.0.1:9 ,https=127.0.0.1:9 ,ftp=127.0.0.1:9", "about:blank"],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
PROCS.append(edge)
WS = None
try:
    WS = CDP(CDP_PORT, timeout=120)
    RESULT["browser_version"] = WS.version().get("product")
    WS.send("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 1000, "deviceScaleFactor": 1, "mobile": False,
    })
    WS.send("Page.addScriptToEvaluateOnNewDocument", {"source": """
        window.__alerts = [];
        window.alert = m => { window.__alerts.push(String(m)); };
        window.__sessionPosts = 0;
        const originalFetch = window.fetch;
        window.fetch = function(url, options) {
            if (String(url) === '/api/session' && ((options || {}).method || '').toUpperCase() === 'POST') {
                window.__sessionPosts += 1;
            }
            return originalFetch.apply(this, arguments);
        };
    """})
    WS.navigate(BASE, wait=2.0)
    WS.wait_js("!!document.querySelector('#scenario-select option[value=\"scenario_1\"]')"
               " && !!document.querySelector('#participant-checkboxes input[type=checkbox]')", timeout=60)
    WS.wait_js("!document.getElementById('app-container').classList.contains('hidden')", timeout=30)
    check("隔离页面加载且无需真实凭据", True, WS.js("location.href"))

    WS.click("#btn-new-session-alt")
    WS.wait_js("!document.getElementById('btn-start').classList.contains('hidden')"
               " && document.getElementById('btn-start').disabled", timeout=15)
    WS.click("#btn-new-scenario")
    WS.js("""
        (() => {
            const title = document.getElementById('scenario-title');
            title.value = %s;
            title.dispatchEvent(new Event('input', {bubbles: true}));
            const desc = document.getElementById('scenario-desc');
            desc.value = '验证 A–E 全维度进入离线会话并生成角色话语。';
            desc.dispatchEvent(new Event('input', {bubbles: true}));
            for (const dimension of 'ABCDE') {
                const select = document.getElementById('rubric-' + dimension);
                select.value = '4';
                select.dispatchEvent(new Event('change', {bubbles: true}));
            }
        })()
    """ % json.dumps(TITLE, ensure_ascii=False))
    profile_before = WS.js("""
        (() => ({
            values: Array.from(document.querySelectorAll('#rubric-profile-editor select')).map(s => s.value),
            summary: document.getElementById('rubric-profile-summary').textContent,
            modified: state.scenarioModified,
        }))()
    """)
    check("A–E 全 4 自动得到 100 分与 5 级", profile_before["values"] == ["4"] * 5
          and "100/100" in profile_before["summary"] and state_level_5(WS), profile_before)

    WS.js("""
        (() => {
            for (const dimension of ['B', 'E']) {
                const select = document.getElementById('rubric-' + dimension);
                select.value = '';
                select.dispatchEvent(new Event('change', {bubbles: true}));
            }
        })()
    """)
    nr_profile = WS.js("""
        (() => ({
            values: Array.from(document.querySelectorAll('#rubric-profile-editor select')).map(s => s.value),
            summary: document.getElementById('rubric-profile-summary').textContent,
        }))()
    """)
    check("NR 保留未知且不生成总分", nr_profile["values"] == ["4", "", "4", "4", ""]
          and "含 NR" in nr_profile["summary"] and "不生成总分" in nr_profile["summary"], nr_profile)
    WS.js("""
        (() => {
            for (const dimension of ['B', 'E']) {
                const select = document.getElementById('rubric-' + dimension);
                select.value = '4';
                select.dispatchEvent(new Event('change', {bubbles: true}));
            }
        })()
    """)
    WS.wait_js("document.getElementById('rubric-profile-summary').textContent.includes('100/100')"
               " && state.level === 5", timeout=10)

    WS.screenshot(str(SHOTS / "01_profile_ready.png"))
    WS.click("#btn-save-scenario")
    WS.wait_js("state.currentScenario && String(state.currentScenario.id).startsWith('custom_')"
               " && !state.scenarioModified && !document.getElementById('btn-start').disabled"
               " && !document.getElementById('btn-start').classList.contains('hidden')", timeout=30)
    saved = WS.js("""
        (() => ({
            id: state.currentScenario.id,
            levels: state.currentScenario.rubric_profile.levels,
            startVisible: !!document.getElementById('btn-start').offsetParent,
            startEnabled: !document.getElementById('btn-start').disabled,
            summary: document.getElementById('rubric-profile-summary').textContent,
        }))()
    """)
    check("保存后无需重新选择即可启动", saved["startVisible"] and saved["startEnabled"]
          and saved["levels"] == {d: 4 for d in "ABCDE"}, saved)

    WS.js("""
        (() => {
            const llm = document.getElementById('use-llm');
            if (llm.checked) llm.click();
            for (const cb of document.querySelectorAll('#participant-checkboxes input[type=checkbox]')) {
                if (!cb.checked) cb.click();
            }
        })()
    """)
    controls = WS.js("""
        (() => ({
            useLlm: document.getElementById('use-llm').checked,
            checked: document.querySelectorAll('#participant-checkboxes input[type=checkbox]:checked').length,
        }))()
    """)
    check("离线模式且四角色参与", controls == {"useLlm": False, "checked": 4}, controls)

    WS.click("#btn-start")
    WS.wait_js("document.getElementById('session-badge').textContent === '运行中'"
               " && !document.getElementById('btn-stop').classList.contains('hidden')", timeout=30)
    WS.wait_js("document.querySelectorAll('#messages-list .message.bully,"
               "#messages-list .message.victim, #messages-list .message.bystander_a,"
               "#messages-list .message.bystander_b').length >= 3", timeout=45)
    run = WS.js("""
        (() => ({
            badge: document.getElementById('session-badge').textContent,
            stopVisible: !!document.getElementById('btn-stop').offsetParent,
            scenarioDisabled: document.getElementById('scenario-select').disabled,
            rubricDisabled: Array.from(document.querySelectorAll('#rubric-profile-editor select')).every(s => s.disabled),
            intensity: document.getElementById('value-intensity').textContent,
            distress: document.getElementById('value-distress').textContent,
            frequency: document.getElementById('value-frequency').textContent,
            messages: Array.from(document.querySelectorAll('#messages-list .message')).map(m => ({
                role: Array.from(m.classList).find(c => ['bully','victim','bystander_a','bystander_b'].includes(c)) || 'system',
                text: m.textContent,
            })),
            sessionPosts: window.__sessionPosts,
            alerts: window.__alerts,
        }))()
    """)
    role_messages = [m for m in run["messages"] if m["role"] != "system"]
    check("首轮生成至少三条角色消息", len(role_messages) >= 3
          and "运行出错" not in " ".join(m["text"] for m in run["messages"]), run)
    language_text = " ".join(m["text"] for m in role_messages)
    behavior_evidence = {
        "history": any(mark in language_text for mark in ("以前", "之前", "上次", "那回", "第几回")),
        "power": any(mark in language_text for mark in ("我说了算", "地位", "不敢轻易拒绝", "照做")),
        "impairment": "很难正常上学上课" in language_text,
    }
    check("高等级 B/C/E 进入角色话语", all(behavior_evidence.values()), behavior_evidence)
    check("运行中锁定情景与 A–E 控件", run["badge"] == "运行中" and run["stopVisible"]
          and run["scenarioDisabled"] and run["rubricDisabled"], run)
    check("A/D 独立参数显示为 75%/90%", run["intensity"] == "75%"
          and run["distress"] == "90%", {"intensity": run["intensity"], "distress": run["distress"]})
    check("仅创建一个会话且无启动弹窗", run["sessionPosts"] == 1 and not run["alerts"],
          {"sessionPosts": run["sessionPosts"], "alerts": run["alerts"]})
    WS.screenshot(str(SHOTS / "02_round1_running.png"))
    ignored = [e for e in WS.events if e.get("kind") in ("console.error", "log.error")
               and "favicon.ico" in (e.get("text", "") + e.get("source", ""))]
    errors = [e for e in WS.events if e.get("kind") in ("console.error", "log.error", "uncaught")
              and e not in ignored]
    check("控制台无应用错误或未捕获异常", not errors, {"errors": errors, "ignored_favicon": ignored})
    RESULT["run"] = denorm(run)
    RESULT["browser_events"] = denorm(WS.events)
    RESULT["ok"] = all(c["ok"] for c in RESULT["checks"])
except Exception as exc:
    RESULT["ok"] = False
    RESULT["error"] = repr(exc)
    print("FAIL harness | " + repr(exc), flush=True)
    if WS is not None:
        try:
            RESULT["page_snapshot"] = denorm(WS.js("""
                (() => ({
                    badge: (document.getElementById('session-badge') || {}).textContent,
                    messages: (document.getElementById('messages-list') || {}).innerText,
                    alerts: window.__alerts || [],
                    events: [],
                }))()
            """))
            RESULT["browser_events"] = denorm(WS.events)
            WS.screenshot(str(SHOTS / "failure.png"))
        except Exception as snap_exc:
            RESULT["snapshot_error"] = repr(snap_exc)
finally:
    if WS is not None:
        WS.close()
    RESULT["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    (HERE / "result.json").write_text(json.dumps(RESULT, ensure_ascii=False, indent=2), encoding="utf-8")
    print("RESULT=" + str(HERE / "result.json"), flush=True)
    if not RESULT.get("ok"):
        sys.exit(1)
