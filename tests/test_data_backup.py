import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('backup',ROOT/'scripts/data-backup.py')
backup=importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.base=Path(self.temp.name)
        self.data=self.base/'data'
        (self.data/'keys').mkdir(parents=True)
        (self.data/'files').mkdir()
        (self.data/'database.mv.db').write_bytes(b'synthetic database')
        (self.data/'keys/pilot.key').write_bytes(b'synthetic key')
        (self.data/'files/test.csv.enc').write_bytes(b'synthetic ciphertext')
        self.archive=self.base/'backup.zip'

    def tearDown(self): self.temp.cleanup()

    def test_roundtrip_and_no_overwrite(self):
        backup.backup(self.data,self.archive)
        restored=self.base/'restored'
        backup.restore(self.archive,restored)
        self.assertEqual((restored/'database.mv.db').read_bytes(),b'synthetic database')
        self.assertEqual(self.archive.stat().st_mode & 0o777,0o600)
        with self.assertRaises(ValueError): backup.restore(self.archive,restored)
        with self.assertRaises(ValueError): backup.backup(self.data,self.archive)

    def test_in_use_directory_is_rejected(self):
        with backup.data_lock(self.data):
            result=subprocess.run([sys.executable,str(ROOT/'scripts/data-backup.py'),'backup','--data-dir',str(self.data),'--output',str(self.archive)],capture_output=True,text=True)
        self.assertEqual(result.returncode,1)
        self.assertIn('仍在使用',result.stderr)
        self.assertFalse(self.archive.exists())

    def test_research_wal_and_uploads_restore_as_one_snapshot(self):
        attachment = self.data / 'research/uploads/科研库A/batch/series/1.dcm'
        attachment.parent.mkdir(parents=True)
        attachment.write_bytes(b'synthetic attachment')
        db = sqlite3.connect(self.data / backup.RESEARCH_DB)
        self.addCleanup(db.close)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE workspaces (name TEXT)")
        db.execute("INSERT INTO workspaces VALUES ('synthetic')")
        db.execute("CREATE TABLE pilot_binding (id INTEGER, fingerprint TEXT)")
        db.execute("INSERT INTO pilot_binding VALUES (1,?)", (backup.sha(self.data/'keys/pilot.key'),))
        db.execute("CREATE TABLE import_batches (tenant_id, batch_id, file_count, manifest_json, storage_path)")
        db.execute("INSERT INTO import_batches VALUES ('科研库A','batch',1,?,'uploads')",
                   (json.dumps([{'relativePath':'series/1.dcm'}]),))
        db.commit()
        manifest = backup.backup(self.data, self.archive)
        self.assertEqual(manifest['format'], 2)
        restored = self.base / 'restored'
        backup.restore(self.archive, restored)
        self.assertEqual((restored / attachment.relative_to(self.data)).read_bytes(), attachment.read_bytes())
        copy = sqlite3.connect(restored / backup.RESEARCH_DB)
        self.addCleanup(copy.close)
        self.assertEqual(copy.execute("SELECT name FROM workspaces").fetchone(), ('synthetic',))
        self.assertFalse(any(name.endswith(('-wal', '-shm')) for name in manifest['files']))
        attachment.unlink()
        with self.assertRaisesRegex(ValueError, '缺少登记的上传原件'):
            backup.backup(self.data, self.base / 'missing.zip')
        (self.data/'keys/pilot.key').write_bytes(b'different')
        with self.assertRaisesRegex(ValueError, '密钥不匹配'):
            backup.backup(self.data, self.base / 'unbound.zip')

    def test_partial_research_directory_cannot_create_incomplete_backup(self):
        (self.data / 'research/uploads').mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, '科研数据目录缺少数据库'):
            backup.backup(self.data, self.archive)
        self.assertFalse(self.archive.exists())

    def test_digest_mismatch_does_not_leave_restore_directory(self):
        backup.backup(self.data,self.archive)
        corrupt=self.base/'corrupt.zip'
        with zipfile.ZipFile(self.archive) as source,zipfile.ZipFile(corrupt,'w') as dest:
            for name in source.namelist():
                content=source.read(name)
                if name=='database.mv.db': content=b'X'*len(content)
                dest.writestr(name,content)
        target=self.base/'restore-corrupt'
        with self.assertRaises(ValueError): backup.restore(corrupt,target)
        self.assertFalse(target.exists())

    def test_symlink_and_path_traversal_rejected(self):
        (self.data/'files/link.enc').symlink_to(self.data/'database.mv.db')
        with self.assertRaises(ValueError): backup.backup(self.data,self.archive)
        (self.data/'files/link.enc').unlink()
        backup.backup(self.data,self.archive)
        malicious=self.base/'bad-path.zip'
        with zipfile.ZipFile(self.archive) as source,zipfile.ZipFile(malicious,'w') as dest:
            manifest=json.loads(source.read('manifest.json'))
            manifest['files']['../outside']={'size':1,'sha256':'x'}
            for name in source.namelist():
                dest.writestr(name,json.dumps(manifest) if name=='manifest.json' else source.read(name))
            dest.writestr('../outside',b'x')
        with self.assertRaises(ValueError): backup.restore(malicious,self.base/'malicious')
        self.assertFalse((self.base/'outside').exists())

    def test_malformed_manifest_reports_a_readable_error(self):
        for index,content in enumerate([[],{'format':1,'mode':'LOCAL_H2','files':{'database.mv.db':[],'keys/pilot.key':{}}}]):
            archive=self.base/f'malformed-{index}.zip'
            with zipfile.ZipFile(archive,'w') as dest:
                dest.writestr('manifest.json',json.dumps(content))
                if isinstance(content,dict):
                    dest.writestr('database.mv.db',b'x')
                    dest.writestr('keys/pilot.key',b'x')
            result=subprocess.run([sys.executable,str(ROOT/'scripts/data-backup.py'),'restore',str(archive),'--destination',str(self.base/f'bad-{index}')],capture_output=True,text=True)
            self.assertEqual(result.returncode,1)
            self.assertIn('未完成',result.stderr)
            self.assertNotIn('Traceback',result.stderr)


if __name__=='__main__': unittest.main()
