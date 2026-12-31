#!/usr/bin/env python3
"""Launch an isolated real Java server and exercise the local pilot over HTTP.

Uses synthetic fixtures only. Never connects to an already-running/user database.
"""
import argparse
import hashlib
import io
import http.cookiejar
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/fixtures/synthetic'
SCHEMAS = json.loads((ROOT / 'docs/openapi.json').read_text())


class Client:
    def __init__(self, base):
        self.base = base
        self.csrf = ''
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def call(self, method, path, body=None, expected=200, multipart=None, headers=None, csrf=True, schema=None, research=False):
        request_headers = dict(headers or {})
        if (method != 'GET' or path.endswith('/download')) and csrf and self.csrf:
            request_headers['X-CSRF-Token'] = self.csrf
        raw = None
        if multipart:
            boundary = 'PilotSynthetic' + secrets.token_hex(8)
            pieces = []
            for key, value in multipart['fields'].items():
                pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
            pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{multipart["filename"]}"\r\nContent-Type: text/csv\r\n\r\n'.encode())
            pieces.append(multipart['bytes'])
            pieces.append(f'\r\n--{boundary}--\r\n'.encode())
            raw = b''.join(pieces)
            request_headers['Content-Type'] = f'multipart/form-data; boundary={boundary}'
        elif body is not None:
            raw = json.dumps(body,ensure_ascii=False).encode()
            request_headers['Content-Type'] = 'application/json'
        base = self.base.replace('/api/pilot/v1', '/api/research/v1') if research else self.base
        req = urllib.request.Request(base + path, data=raw, headers=request_headers, method=method)
        try:
            with self.opener.open(req, timeout=180 if path == '/oncology/import' else 30) as response:
                status, content_type, content = response.status, response.headers.get('Content-Type',''), response.read()
        except urllib.error.HTTPError as error:
            status, content_type, content = error.code, error.headers.get('Content-Type',''), error.read()
        wanted = expected if isinstance(expected,tuple) else (expected,)
        assert status in wanted, f'{method} {path}: expected {wanted}, got {status}: {content[:500].decode(errors="replace")}'
        if 'application/json' not in content_type:
            return content
        result = json.loads(content)
        if status != 200:
            assert result.get('code') != 0, '失败不能返回成功码'
            return result
        assert result.get('code') == (200 if research else 0) and 'data' in result, '非法成功响应'
        data = result['data']
        if isinstance(data,dict) and 'csrfToken' in data:
            self.csrf=data['csrfToken']
        if schema:
            import jsonschema
            resolved = {'$ref':f'#/components/schemas/{schema}','components':SCHEMAS['components']}
            jsonschema.Draft7Validator(resolved).validate(data)
        return data

    def study(self, method, path, body=None, workspace='DOC_LUNG_COHORT', **options):
        headers = {'X-LingShu-Tenant': workspace, **options.pop('headers', {})}
        return self.call(method, path, body, research=True, headers=headers, **options)

    def upload(self,name,purpose='synthetic-test',expected=200,filename=None):
        return self.call('POST','/batches',expected=expected,multipart={'filename':filename or name,'bytes':(FIXTURES/name).read_bytes(),'fields':{'name':'合成验收 '+name,'purpose':purpose,'domain':'LAB' if name=='labs.csv' else 'VISIT'}},schema='Batch' if expected==200 else None)


class Server:
    def __init__(self,java,jar,folder):
        self.java,self.jar,self.folder=java,jar,folder
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0)); self.port=listener.getsockname()[1]
        self.base=f'http://127.0.0.1:{self.port}/api/pilot/v1'
        self.process=None
        self.log=None

    def start(self,data):
        env=os.environ.copy()
        env.update(PILOT_DATA_DIR=str(data),SPRING_PROFILES_ACTIVE='local',PILOT_HOSPITAL_ID='SYNTHETIC_ONLY',
                   PILOT_RESEARCH_ENABLED='true', PILOT_PYTHON=sys.executable)
        self.log=(self.folder/'server.log').open('ab')
        self.process=subprocess.Popen([self.java,'-jar',str(self.jar),f'--server.port={self.port}','--server.address=127.0.0.1'],cwd=ROOT,env=env,stdout=self.log,stderr=subprocess.STDOUT)
        deadline=time.monotonic()+45
        while time.monotonic()<deadline:
            if self.process.poll() is not None:
                raise RuntimeError('隔离服务启动失败：'+(self.folder/'server.log').read_text(errors='replace')[-4500:])
            try:
                Client(self.base).call('GET','/setup/status')
                return
            except (OSError,AssertionError): time.sleep(.2)
        raise RuntimeError('隔离服务启动超时')

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try: self.process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.process.kill(); self.process.wait()
                raise RuntimeError('服务未能正常退出，测试失败；没有把强制停止当作正常恢复通过。')
        if self.log: self.log.close()


def run(java,jar,output):
    results=[]
    def check(label):
        results.append(label); print(f'通过：{label}',flush=True)
    with tempfile.TemporaryDirectory(prefix='lingshu-http-') as temporary:
        folder=Path(temporary)
        data=folder/'data'
        server=Server(java,jar,folder)
        try:
            server.start(data)
            anonymous=Client(server.base)
            anonymous.call('GET','/records',expected=401)
            anonymous.study('GET', '/bootstrap', expected=401)
            assert anonymous.call('GET','/setup/status',schema='SetupStatus')['setupRequired']
            try:
                urllib.request.urlopen(f'http://127.0.0.1:{server.port}/api/v1/qc/rules')
                raise AssertionError('旧模拟API不应在local模式开放')
            except urllib.error.HTTPError as error:
                assert error.code in (403,404,410)
            check('未登录拒绝、旧模拟API关闭')

            password='Synthetic1-'+secrets.token_urlsafe(18)
            admin=Client(server.base)
            admin.call('POST','/setup',{'username':'bootstrap','password':password,'displayName':'合成管理员'},schema='Session')
            anonymous.call('POST','/setup',{'username':'second','password':password,'displayName':'第二管理员'},expected=(403,409))
            sessions={}
            for username,role in [('operator','OPERATOR'),('reviewer_a','REVIEWER'),('reviewer_b','REVIEWER'),('analyst','VIEWER')]:
                admin.call('POST','/users',{'username':username,'password':password,'displayName':'合成 '+username,'role':role},schema='User')
                client=Client(server.base)
                client.call('POST','/auth/login',{'username':username,'password':password},schema='Session')
                sessions[username]=client
            op,ra,rb,viewer=(sessions[n] for n in ('operator','reviewer_a','reviewer_b','analyst'))
            anonymous.call('POST','/auth/login',{'username':'analyst','password':'wrong-synthetic-password'},expected=401)
            viewer.call('GET','/users',expected=403)
            op.call('POST','/templates',{'name':'blocked','domain':'VISIT','mapping':{}},expected=403,csrf=False)
            op.call('POST','/templates',{'name':'blocked','domain':'VISIT','mapping':{}},expected=403,headers={'Origin':'https://untrusted.invalid'})
            check('一次性初始化、真实账号角色、CSRF与来源检查')

            viewer.upload('visits.csv',expected=403)
            op.upload('visits.csv',filename='patient.dcm',expected=(400,415))
            batch=op.upload('visits.csv')
            batch_id=batch['id']
            same=op.upload('visits.csv')
            assert same['id']==batch_id and same['duplicate']
            op.upload('visits.csv',purpose='different-synthetic-purpose',expected=409)
            mapping={'patientId':'患者编号','visitId':'就诊编号','department':'科室','visitDate':'就诊日期'}
            op.call('POST',f'/batches/{batch_id}/process',{'mapping':{'unexpected':'姓名'}},expected=400)
            processed=op.call('POST',f'/batches/{batch_id}/process',{'mapping':mapping,'templateName':'合成就诊模板'},schema='Batch')
            assert processed['totalRows']==3 and processed['validRows']==3 and processed['issueRows']==0
            rows=op.call('GET',f'/batches/{batch_id}/records')
            assert len(rows)==3 and all(x['patientKey'] not in ('SYN-P001','SYN-P002','SYN-P003') for x in rows)
            assert '合成姓名' not in json.dumps(rows,ensure_ascii=False)
            assert viewer.call('GET','/records',schema='RecordPage')['total']==0
            op.call('POST',f'/batches/{batch_id}/review',{'decision':'APPROVE','comment':'自审应拒绝'},expected=403)
            published=ra.call('POST',f'/batches/{batch_id}/review',{'decision':'APPROVE','comment':'合成数据独立核对'},schema='Batch')
            assert published['status']=='PUBLISHED'
            found=viewer.call('GET','/records',schema='RecordPage')
            assert found['total']==3
            patient_keys=sorted(x['patientKey'] for x in found['items'])
            check('真实上传、正确CSV解析、去标识、幂等、独立发布与查询')

            request={'batchId':batch_id,'fields':['patientKey','visitKey','department','visitDate'],'purpose':'合成导出验收','expiresInHours':24,'maxDownloads':1}
            exp=viewer.call('POST','/exports',request,schema='ExportRequest')
            eid=exp['id']
            viewer.call('GET',f'/exports/{eid}/download',expected=(403,409))
            viewer.call('POST',f'/exports/{eid}/review',{'decision':'APPROVE','comment':'自审应拒绝'},expected=403)
            first=ra.call('POST',f'/exports/{eid}/review',{'decision':'APPROVE','comment':'合成一审'},schema='ExportRequest')
            assert first['status']=='PENDING_SECOND'
            ra.call('POST',f'/exports/{eid}/review',{'decision':'APPROVE','comment':'重复应拒绝'},expected=(403,409))
            final=rb.call('POST',f'/exports/{eid}/review',{'decision':'APPROVE','comment':'合成二审'},schema='ExportRequest')
            assert final['status']=='APPROVED'
            viewer.call('GET',f'/exports/{eid}/download',expected=403,csrf=False)
            admin.call('GET',f'/exports/{eid}/download',expected=403)
            csv=viewer.call('GET',f'/exports/{eid}/download')
            assert isinstance(csv,bytes) and b'patientKey' in csv and b'SYN-P001' not in csv
            viewer.call('GET',f'/exports/{eid}/download',expected=(403,409,410))
            current=next(x for x in viewer.call('GET','/exports') if x['id']==eid)
            assert current['downloadCount']==1
            if current.get('fileHash'): assert current['fileHash']==hashlib.sha256(csv).hexdigest()
            check('双账号审批、申请范围、仅申请人下载、下载额度和文件摘要')

            bad=op.upload('visits-with-errors.csv')
            bid=bad['id']
            checked=op.call('POST',f'/batches/{bid}/process',{'mapping':mapping},schema='Batch')
            assert checked['issueRows']>0
            issues=op.call('GET',f'/batches/{bid}/issues')
            assert {'REQUIRED','DATE','DUPLICATE'} <= {i['rule'] for i in issues}
            ra.call('POST',f'/batches/{bid}/review',{'decision':'APPROVE','comment':'坏数据应阻断'},expected=(400,409))
            invalid=sorted({i['rowNumber'] for i in issues if not i['resolved']})
            op.call('POST',f'/batches/{bid}/exclude',{'rows':invalid,'reason':''},expected=400)
            excluded=op.call('POST',f'/batches/{bid}/exclude',{'rows':invalid,'reason':'合成验收：隔离无效源记录'},schema='Batch')
            assert excluded['excludedRows']==len(invalid)
            ra.call('POST',f'/batches/{bid}/review',{'decision':'APPROVE','comment':'核对隔离说明后发布'},schema='Batch')
            check('必填/日期/重复规则、问题门禁、附理由隔离及重新审核')

            lab=op.upload('labs.csv')
            labmap={'patientId':'patient','visitId':'visit','department':'department','visitDate':'visit_date','testName':'test_name','value':'result','unit':'unit','testDate':'test_date'}
            labprocessed=op.call('POST',f'/batches/{lab["id"]}/process',{'mapping':labmap},schema='Batch')
            assert labprocessed['validRows']==2
            labrows=op.call('GET',f'/batches/{lab["id"]}/records')
            assert set(x['patientKey'] for x in labrows)<=set(patient_keys)
            check('检验CSV与就诊CSV稳定患者键关联')

            # Use the user's actual session via the gateway. Neither Python's port nor the
            # signed-in identity is supplied by the browser.
            target = 'DOC_LUNG_COHORT'
            transfer = '/bridge/import-published'
            visits_payload = {'batchId': batch_id, 'workspaceId': target}
            lab_payload = {'batchId': lab['id'], 'workspaceId': target}
            viewer.study('POST', transfer, visits_payload, expected=403,
                         headers={'X-Research-Role': 'ADMIN', 'X-Research-User': admin.csrf[:8]})
            op.study('POST', transfer, visits_payload, expected=403, csrf=False)
            op.study('POST', transfer, dict(visits_payload, records=[]), expected=400)
            op.study('POST', transfer, lab_payload, expected=409)
            ra.call('POST', f'/batches/{lab["id"]}/review', {'decision':'APPROVE','comment':'核对检验样本'})
            op.study('POST', transfer, lab_payload, expected=400)
            assert op.study('POST', transfer, visits_payload)['importedRows'] == 3
            assert op.study('POST', transfer, visits_payload)['duplicate']
            assert op.study('POST', transfer, lab_payload)['importedRows'] == 2
            state = op.study('GET', '/bootstrap')
            assert len(state['episodes']) == 3 and sum(ep['lisMetricCount'] for ep in state['episodes']) == 2
            assert 'SYN-P00' not in json.dumps(state) and '合成姓名' not in json.dumps(state, ensure_ascii=False)
            assert not viewer.study('GET', '/bootstrap')['episodes']
            check('统一登录、科研角色、禁止伪造行、已发布就诊和检验转入及去重')

            dataset = op.study('POST', '/datasets', {'name':'合成就诊和检验','versionTag':'v1'})
            dsid = dataset['datasetId']
            release = ra.study('GET', '/release')
            decision = {'version':release['version'], 'comment':'按合成样本独立复核'}
            op.study('POST', '/release/publish', decision, expected=403)
            ra.study('POST', '/release/publish', dict(decision, version=1), expected=409)
            assert ra.study('POST', '/release/publish', decision)['status'] == 'PUBLISHED'
            search = viewer.study('POST', '/cdr/multimodal-search', {'requireModalities':['LIS']})
            assert search['total'] == 2 and all('rawSyxh' not in row for row in search['items'])
            viewer.study('GET', '/datasets/' + dsid + '/export?format=zip', expected=403)
            viewer.study('POST', '/datasets', {'name':'越权'}, expected=403)
            check('科研库独立版本审核、按模态检索、阻止直接导出与越权编辑')

            settings = {'datasetId':dsid, 'format':'zip', 'purpose':'合成科研测试', 'expiresInHours':2, 'maxDownloads':2}
            request1 = viewer.study('POST', '/exports', settings)
            path = '/exports/' + request1['id']
            research_download = path + '/download'
            approve = {'decision':'APPROVE','comment':'核对合成文件格式及范围'}
            viewer.study('POST', path + '/review', approve, expected=403)
            assert ra.study('POST', path + '/review', approve)['status'] == 'PENDING_SECOND'
            ra.study('POST', path + '/review', approve, expected=403)
            viewer.study('POST', research_download, {}, expected=403)
            assert rb.study('POST', path + '/review', approve)['status'] == 'APPROVED'
            admin.study('POST', research_download, {}, expected=403)
            artifact = viewer.study('POST', research_download, {})
            assert hashlib.sha256(artifact).hexdigest() == request1['fileHash']
            with zipfile.ZipFile(io.BytesIO(artifact)) as z:
                assert json.loads(z.read('manifest.json'))['datasetId'] == dsid
                raw_rows = z.read('episodes.jsonl').splitlines()
                assert len(raw_rows) == 3 and sum(len(json.loads(r)['lis_measurements']) for r in raw_rows) == 2
            assert viewer.study('GET', '/exports')[0]['downloadCount'] == 1
            assert ra.study('GET', '/audit/verify')['valid']
            check('科研 ZIP 冻结、双人审批、仅申请人下载、摘要与包内记录、审计链')

            independent = op.study('POST', '/workspaces', {'hospitalName':'合成多模态验收库','withSampleCases':False})['tenantId']
            sample = op.study('GET', '/ingestion/sample-zip', workspace=independent)
            package = {'fields':{'metadata':json.dumps({'packageName':'synthetic.zip'})},
                       'filename':'synthetic.zip','bytes':sample}
            uploaded = op.study('POST', '/ingestion/upload', workspace=independent, multipart=package)
            assert uploaded['ingestedCounts']['visits'] == 1 and uploaded['ingestedCounts']['labs'] == 2
            image_path = '/pacs/series/' + uploaded['batchId'] + '_DCM01/dicom?slice=2'
            slide_path = '/pathology/slides/' + uploaded['batchId'] + '_SLIDE01/image'
            with zipfile.ZipFile(io.BytesIO(sample)) as sample_zip:
                frame = sample_zip.read('pacs/HRCT_CHEST_1.0mm/slice_002.dcm')
                slide = sample_zip.read('pathology/DR_ZY20261201_HE_40x.svg')
            assert op.study('GET', image_path, workspace=independent) == frame
            assert op.study('GET', slide_path, workspace=independent) == slide
            viewer.study('GET', image_path, workspace=independent, expected=403)
            viewer.study('GET', slide_path, workspace=independent, expected=403)
            check('加密原件按帧解密读取，影像和病理与源文件逐字节一致，查询者不能获取原件')
            current = op.study('GET', '/bootstrap', workspace=independent)
            episodes = current['episodes']
            visit, = (e for e in episodes if e['visitTypeStd'] != '独立资料')
            assets = [e for e in episodes if e['visitTypeStd'] == '独立资料']
            assert sorted(e['modalitiesBitmap'] for e in assets) == [['PACS'], ['PATHOLOGY']]
            assert all(e['personId'] != visit['personId'] for e in assets)
            assert set(visit['modalitiesBitmap']) == {'HIS','LIS'} and visit['lisMetricCount'] == 1
            lab, = (o for o in current['orphanRecords'] if o['modality'] == 'LIS')
            assert lab['candidateEpisodeIds'] == [visit['episodeId']]
            proposal = dict(action='LINK', modality='LIS', recordId=lab['recordId'],
                            episodeId=visit['episodeId'], basis='来源系统已确认归属')
            assert op.study('POST','/fusion/links',proposal,workspace=independent)['status']=='PENDING'
            viewer.study('GET','/fusion/links',workspace=independent,expected=403)
            assert op.study('GET','/bootstrap',workspace=independent)['episodes'] == episodes
            assert not viewer.study('GET', '/bootstrap', workspace=independent)['episodes']
            check('通过统一入口新建空库并上传合成多模态 ZIP，不混入其他科研库')

            second=viewer.call('POST','/exports',{**request,'purpose':'独立的合成撤回验收'},schema='ExportRequest')
            for reviewer in (ra,rb): reviewer.call('POST',f'/exports/{second["id"]}/review',{'decision':'APPROVE','comment':'撤回联动验收'},schema='ExportRequest')
            ra.call('POST',f'/batches/{batch_id}/revoke',{'reason':'合成撤回验收'},schema='Batch')
            viewer.study('GET', '/bootstrap', expected=409)
            viewer.study('POST', research_download, {}, expected=409)
            assert any(w.get('sourceUnavailable') and w['tenantId']=='DOC_LUNG_COHORT'
                       for w in viewer.study('GET', '/workspaces'))
            check('院内来源撤回后，相关科研库停止查询和下载，其他库仍可访问')
            viewer.call('GET',f'/exports/{second["id"]}/download',expected=(403,409,410))
            assert viewer.call('GET','/records?batchId='+batch_id,schema='RecordPage')['total']==0
            audit=admin.call('GET','/audit?limit=500')
            assert len(audit)>10 and all('password' not in json.dumps(x).lower() for x in audit)
            check('撤回后查询/下载失效、真实审计记录')

            destination=folder/'backup.zip'
            busy=subprocess.run([sys.executable,str(ROOT/'scripts/data-backup.py'),'backup','--data-dir',str(data),'--output',str(destination)],capture_output=True,text=True)
            assert busy.returncode!=0 and not destination.exists(), '运行中的数据库不能直接文件备份'
            server.stop()
            server.start(data)
            persisted=Client(server.base)
            assert not persisted.call('GET','/setup/status')['setupRequired']
            persisted.call('POST','/auth/login',{'username':'analyst','password':password},schema='Session')
            after=next(x for x in persisted.call('GET','/exports') if x['id']==eid)
            assert after['downloadCount']==1
            assert persisted.call('GET','/records',schema='RecordPage')['total']>=1
            persisted.study('GET', '/bootstrap', expected=409)
            assert any(w['tenantId']==independent for w in persisted.study('GET','/workspaces'))
            check('服务重启保留账号、批次、导出次数与已发布记录')

            server.stop()
            subprocess.run([sys.executable,str(ROOT/'scripts/data-backup.py'),'backup','--data-dir',str(data),'--output',str(destination)],check=True,capture_output=True,text=True)
            restored=folder/'restored'
            subprocess.run([sys.executable,str(ROOT/'scripts/data-backup.py'),'restore',str(destination),'--destination',str(restored)],check=True,capture_output=True,text=True)
            server.start(restored)
            recovered=Client(server.base)
            recovered.call('POST','/auth/login',{'username':'operator','password':password},schema='Session')
            recovered_rows=recovered.call('GET',f'/batches/{batch_id}/records')
            assert sorted(x['patientKey'] for x in recovered_rows)==patient_keys
            assert any(x['id']==batch_id for x in recovered.call('GET','/batches'))
            recovered.study('GET', '/bootstrap', expected=409)
            restored_workspace = recovered.study('GET', '/bootstrap', workspace=independent)
            assert restored_workspace['episodes'] == episodes and len(restored_workspace['importBatches']) == 1
            originals = [p for p in (restored/'research'/'uploads'/independent).rglob('*') if p.is_file()]
            assert originals and all(p.read_bytes().startswith(b'LSP-UPLOAD\x01') for p in originals)
            assert recovered.study('GET', image_path, workspace=independent) == frame
            assert recovered.study('GET', slide_path, workspace=independent) == slide
            check('科研库和上传文件随院内库一起恢复，撤回状态保留')
            reviewer = Client(server.base)
            reviewer.call('POST','/auth/login',{'username':'reviewer_a','password':password},schema='Session')
            pending, = reviewer.study('GET','/fusion/links',workspace=independent)['pending']
            assert pending['canReview'] and not pending['stale'] and pending['recordId']==lab['recordId']
            decision = dict(action='APPROVE',id=pending['id'],proof=pending['proof'])
            recovered.study('POST','/fusion/links',decision,workspace=independent,expected=403)
            assert reviewer.study('POST','/fusion/links',decision,workspace=independent)['status']=='APPROVED'
            linked = recovered.study('GET','/bootstrap',workspace=independent)['episodes']
            assert next(e for e in linked if e['episodeId']==visit['episodeId'])['lisMetricCount'] == 2
            check('历史库待核对原件恢复后仍需独立复核，批准后仅挂接指定检验')
            check('停服完整备份、摘要校验、新目录恢复、密钥与数据一致')
            output.parent.mkdir(parents=True,exist_ok=True)
            output.write_text(json.dumps({'success':True,'data':'synthetic_only','checks':results,'runtime':'LOCAL_H2_SQLITE','external_hospital_verified':False},ensure_ascii=False,indent=2)+'\n')
        finally:
            server.stop()
            output.parent.mkdir(parents=True,exist_ok=True)
            if (folder/'server.log').exists(): shutil.copy2(folder/'server.log',output.parent/'smoke-server.log')
    print(f'完整HTTP验收通过，报告：{output}',flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--java',default=shutil.which('java'))
    parser.add_argument('--jar',type=Path,default=ROOT/'backend-java/target/med-multimodal-gov-server-1.0.0-SNAPSHOT.jar')
    parser.add_argument('--output',type=Path,default=ROOT/'output/verification/http-smoke.json')
    args=parser.parse_args()
    if not args.jar.is_file(): parser.error('请先执行 bash scripts/build.sh。')
    run(args.java,args.jar,args.output)


if __name__=='__main__': main()
