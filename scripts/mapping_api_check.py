"""Local HTTPS test of full model transport, no external request."""
import datetime
import http.server
import ipaddress
import json
import os
import shutil
import ssl
import sys
import tempfile
import threading
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from playwright.sync_api import sync_playwright, expect
from project_browser import ChromeCheck, button
from project_spaces_check import pc, authorize, OUT, PURPOSE, SCOPE

sys.path.insert(0, str(pc.ROOT/"backend-python"))
from app import mapping_model as model
requests=[]
class Sink(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        assert self.headers["Authorization"]=="Bearer integration-placeholder"
        assert self.path=="/models-test/v1/chat/completions"
        received=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert set(received)=={'temperature','max_tokens','model','response_format','messages','stream'}
        assert received['model']=="local-simulation"
        body=json.loads(received['messages'][1]['content'])
        requests.append(body)
        assert set(body)=={'name','specimen','unit','method','choices'}
        picked=next(k for k,row in body["choices"].items() if row["name"].startswith("Glucose [Mass/volume]"))
        raw=json.dumps({"choices":[{"finish_reason":"stop","message":{"content":json.dumps({"choice":picked,"reason":"MATCH"})}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    def log_message(self,*args): pass
with tempfile.TemporaryDirectory(prefix='mock-mapping-') as tmp:
    p=Path(tmp)
    key=ec.generate_private_key(ec.SECP256R1())
    subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"Mapping TLS Test")])
    now=datetime.datetime.now(datetime.timezone.utc)
    certificate=(x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now-datetime.timedelta(minutes=3))
        .not_valid_after(now+datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),critical=False)
        .sign(key,hashes.SHA256()))
    (p/"cert").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (p/"server").write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(p/"cert",p/"server")
    (p/"token").write_text("integration-placeholder")
    (p/"token").chmod(0o600)
    with http.server.HTTPServer(("127.0.0.1",0),Sink) as srv:
        srv.socket=ctx.wrap_socket(srv.socket,server_side=True)
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        base = f"https://127.0.0.1:{srv.server_port}/models-test/v1"
        # Trust this test certificate only in the temporary worker. No change to the machine CA store.
        try:
            model.direct(type("Test", (), {"full_url":base, "data":b"", "headers":{}}), 4)
            raise AssertionError("untrusted TLS certificate accepted")
        except ssl.SSLCertVerificationError:
            assert not requests
        worker = p/"worker.py"
        worker.write_text(f"""import os, sys
os.environ['SSL_CERT_FILE'] = {str(p/'cert')!r}
sys.path.insert(0, {str(pc.ROOT/'backend-python')!r})
from app.server import main
main()
""")
        os.environ.update(PILOT_RESEARCH_SCRIPT=str(worker), PILOT_MAPPING_CONFIG=str(p/"config"))
        pilot = pc.smoke.Server(shutil.which("java"), os.getenv("PILOT_QA_JAR") or pc.JAR, p)
        try:
            pilot.start(p/"data")
            a = pc.Audit(pilot)
            q = a.query
            a.tid = q("POST", "/projects", dict(title="模拟外部比对", goal=PURPOSE, scope=SCOPE))["tenantId"]
            authorize(a, {"review_a":"REVIEW"})
            header = q("GET", "/feeds")["extended"]
            lines = [",".join(header), "1,HIS,UPSERT,V123,V123,P321,2026-04-04,测试科室,T1,合成诊断,,,2026-04-04T08:00:00Z,,,,,,,",
                     "2,LIS,UPSERT,L123,V123,P321,2026-04-04,,X123,GLU,118,mg/dL,2026-04-04T08:30:00Z,血清,,,,,,"]
            body = dict(source="CSV", csv="\n".join(lines))
            preview = q("POST", "/feeds/preview", body)
            q("POST", "/feeds/run", dict(body,token=preview["token"]))
            cfg = dict(mode="external", model="local-simulation", keyFile=str(p/"token"),
                       tenantIds=["OTHER"], allowExternal=True, dailyLimit=1, baseUrl=base)
            (p/"config").write_text(json.dumps(cfg))
            assert q("GET", "/standards/catalog")["features"]["model"]["mode"] == "off"
            (p/"config").write_text(json.dumps(dict(cfg, tenantIds=[a.tid])))
            catalog = q("GET", "/standards/catalog")
            assert catalog["features"]["model"]["remaining"] == 1
            assert not q("GET", "/qc/scan")["model"]
            fields = dict(domain="LIS",headers=["报出时间","采集单编号","联系电话"])
            check = q("POST","/ingestion/fields",fields)
            assert not check["model"] and not check["columns"][2].get("eligible")
            q("POST","/ingestion/fields",dict(fields,ask=[0]),expected=403)
            q("POST", "/qc/assist", {"aim":"ALL"}, expected=403)
            assert not requests
            key = next(r["key"] for r in catalog["items"] if r["localCode"]=="X123")
            q("POST", "/standards/batch", dict(keys=[key],aliases=True), expected=403)
            draft = q("POST", "/qc/draft", dict(instruction="原码 X123 的检验结果为空时提示"))
            assert draft["source"]=="本地模板" and not draft["model"] and draft["code"]=="LAB-VALUE@X123"
            assert not requests
            req = dict(key=key, revision=0)
            q("POST", "/standards/assist", req, expected=403)
            q("POST", "/standards/assist", {"instruction":"只看葡萄糖"}, expected=403)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="chrome", headless=True)
                ui = ChromeCheck(a, browser, OUT/"api-browser")
                page = ui.login("operator")
                ui.go(page, ui.base+"/research/governance?tenantId="+a.tid)
                page.get_by_label("检索标准映射").fill("X123")
                button(page,"映射").click()
                dialog = page.get_by_role("dialog")
                expect(dialog).to_contain_text("127.0.0.1 · 今日项目剩余 1 / 1")
                ui.capture(page, "before")
                assert not requests
                send = button(page, "同意发送标准词条并比对")
                send.click()
                expect(dialog).to_contain_text("2345-7 候选与规则一致", timeout=12000)
                expect(dialog).to_contain_text("今日项目剩余 0 / 1")
                expect(send).to_be_disabled()
                ui.capture(page, "after")
                assert not ui.errors
                browser.close()
            q("POST","/standards/assist",dict(req,confirmed=True),expected=429)
            assert q("GET","/audit/verify",client=a.review_a)["valid"]
            assert len(requests)==1 and requests[0]["name"]=="葡萄糖"
            assert not any(word in json.dumps(requests) for word in
                           ("V123","X123","L123","P321","118","2026-04","GLU",key,a.tid))
            print("PASS · TLS · 禁止外部字段映射、批量比对和规则起草 · 项目范围 · 逐条同意 · 仅公共词典 · 限额与审计 · 未调用真实厂商")
        finally:
            pilot.stop()
            srv.shutdown()
