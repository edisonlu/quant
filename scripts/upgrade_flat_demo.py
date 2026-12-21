"""One-time guarded rollout for an existing demo process. Exit on operator changes."""
import argparse
import json
import time
from pathlib import Path

from scripts.active_demo import Demo, owner_credentials
from scripts.demo_gate import gate, ensure_free
from web import state as st


def inspect_target(ws, pod_id, pid, *, refresh_guarded=False):
    reg = json.loads(ws.runtime_procs_path.read_text(encoding="utf8"))
    entry = reg.get(pod_id,{})
    if entry.get("pid")!=pid or (entry.get("ai_guard") and not refresh_guarded) or not st.is_pid_alive(pid):
        return None
    cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    if pod_id.encode() not in cmd or not any(x.endswith(b"/run_okx_demo.py") for x in cmd):
        return None
    cfg = st.load_pods_config(ws.pods_path,create_if_missing=False)
    pod = next((p for p in cfg.pods if p.pod_id==pod_id),None)
    if not pod or not pod.enabled or len(pod.coins)!=1 or cfg.close_on_stop:
        return None
    return pod


def local_flat(ws,pod_id):
    rows = st.PodStateStore(st.pod_state_file(pod_id,ws.state_dir)).read_all()
    return bool(rows) and all(not float(r["virtual_qty"]) and not r.get("reconciliation")
                              and not r.get("rule_state",{}).get("pending") for r in rows.values())


def rollout(pod_id,pid, *, refresh_guarded=False):
    owner = next(u for u in st.users_db.list_users() if u.is_legacy_owner)
    ws = st.tenant_ws(owner)
    manager = st.get_proc_mgr(ws)
    def target():
        return inspect_target(ws,pod_id,pid,refresh_guarded=refresh_guarded)
    original = target()
    if not original:
        return
    coin, = original.coins
    print("Waiting for verified flat demo position",coin,pid)
    while True:
        try:
            if target()!=original:
                return
            if local_flat(ws,pod_id):
                raw = owner_credentials()
                api = Demo(raw,coin)
                if raw["is_active"] and not api.positions() and not api.pending():
                    with manager.lifecycle_lock, gate():
                        if target()!=original:
                            return
                        ensure_free(True,[coin])
                        if (raw==owner_credentials() and not api.positions() and local_flat(ws,pod_id)
                                and 60<time.time()%900<840):
                            break
        except Exception as exc:
            print("Deferred",type(exc).__name__)
        time.sleep(30)
    with manager.lifecycle_lock, gate():
        if target()!=original:
            return
        ensure_free(True,[coin])
        if (raw!=owner_credentials() or api.pending() or api.positions() or not local_flat(ws,pod_id)
                or not 60<time.time()%900<840):
            raise RuntimeError("position changed before handover")
        manager.stop_pod(pod_id)
        if st.is_pid_alive(pid):
            raise RuntimeError("old process still running")
        manager._start_locked(pod_id)
    time.sleep(15)
    if not manager.pod_status(pod_id)["running"]:
        raise RuntimeError("process failed to start")
    print("Guard enabled",coin)


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("pod_id")
    parser.add_argument("pid",type=int)
    parser.add_argument("--refresh-guarded",action="store_true")
    args = parser.parse_args()
    rollout(args.pod_id,args.pid,refresh_guarded=args.refresh_guarded)
