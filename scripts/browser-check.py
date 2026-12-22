"""Run the integrated UI against a fresh isolated service using synthetic data."""
import importlib.util
import json
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("smoke", ROOT / "scripts/smoke-test.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


def main():
    jar = ROOT / "backend-java/target/med-multimodal-gov-server-1.0.0-SNAPSHOT.jar"
    if not jar.is_file():
        raise SystemExit("请先执行 make build")
    with tempfile.TemporaryDirectory(prefix="lingshu-ui-") as temporary:
        folder = Path(temporary)
        server = smoke.Server(shutil.which("java"), jar, folder)
        try:
            server.start(folder / "data")
            password = "Synthetic1-" + secrets.token_urlsafe(18)
            admin = smoke.Client(server.base)
            admin.call("POST", "/setup", {"username": "bootstrap", "password": password, "displayName": "合成管理员"})
            for name, role in [("operator", "OPERATOR"), ("reviewer_a", "REVIEWER"),
                               ("reviewer_b", "REVIEWER"), ("analyst", "VIEWER")]:
                admin.call("POST", "/users", {"username": name, "password": password,
                                              "displayName": "合成 " + name, "role": role})
            batch = admin.upload("visits.csv")
            path = "/batches/" + batch["id"]
            admin.call("POST", path + "/process", {"mapping": {
                "patientId": "患者编号", "visitId": "就诊编号", "department": "科室", "visitDate": "就诊日期"}})
            reviewer = smoke.Client(server.base)
            reviewer.call("POST", "/auth/login", {"username": "reviewer_a", "password": password})
            reviewer.call("POST", path + "/review", {"decision": "APPROVE", "comment": "合成数据独立核对"})
            subprocess.run(["node", "frontend-web/tests/integrated-browser.mjs"], cwd=ROOT, check=True,
                           input=json.dumps({"port": server.port, "password": password}), text=True)
        finally:
            server.stop()


if __name__ == "__main__":
    main()
