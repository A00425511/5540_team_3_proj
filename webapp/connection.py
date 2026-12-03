"""Private, single-operator connection and setup helpers."""
import base64
import hashlib
import json
import re
import select
import socketserver
import threading
import uuid
from pathlib import Path

import mysql.connector
import paramiko
from pymongo import MongoClient

ROOT = Path(__file__).resolve().parents[1]
SMU_DATA = '/home/u00/sk_public/mcda_files/project5540/2026/project.json'
TABLE_COLUMNS = {
    'User': 'UserID Email RegisterDate', 'RegisteredUser': 'UserID Username',
    'Admin': 'UserID AdminLevel', 'ProductType': 'TypeID TypeName',
    'Software': 'SoftwareID Brand TypeID ReleaseDate',
    'Evaluation': 'EvaluationID UserID SoftwareID Friendliness Price Features Accuracy EvalDate',
    'Feature': 'FeatureID FeatureName Description', 'SoftwareFeature': 'SoftwareID FeatureID',
    'Collection': 'CollectionID UserID CollectionName Description CreateDate',
    'CollectionItem': 'CollectionID SoftwareID',
}
TABLES = list(TABLE_COLUMNS)


def ident(value):
    if not re.fullmatch(r'[A-Za-z0-9_]{1,64}', value):
        raise ValueError('Database names must contain only letters, numbers and underscores (1–64).')
    return '`' + value + '`'


class FingerprintPolicy(paramiko.MissingHostKeyPolicy):
    def __init__(self, expected):
        self.expected = expected.strip()

    def missing_host_key(self, client, hostname, key):
        fingerprint = 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
        if not self.expected or self.expected != fingerprint:
            raise ValueError('SSH host key is not trusted. Verify the server fingerprint independently and enter it in the connection form. Observed: ' + fingerprint)


class Forwarder(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, transport, host, port):
        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                channel = None
                try:
                    channel = transport.open_channel('direct-tcpip', (host, port), self.client_address, timeout=10)
                    while True:
                        ready, _, _ = select.select([self.request, channel], [], [], 15)
                        if not ready and not transport.is_active():
                            break
                        if self.request in ready:
                            data = self.request.recv(65536)
                            if not data:
                                break
                            channel.sendall(data)
                        if channel in ready:
                            data = channel.recv(65536)
                            if not data:
                                break
                            self.request.sendall(data)
                except (OSError, paramiko.SSHException, EOFError):
                    pass
                finally:
                    if channel is not None:
                        channel.close()
        super().__init__(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()


class Connection:
    def __init__(self):
        self.ssh = None
        self.forwarders = []
        self.config = None
        self.database = None
        self.ready = False
        self.mode = None
        self.label = ''

    def close(self):
        self.ready = False
        if self.ssh:
            self.ssh.close()
        for f in self.forwarders:
            f.close()
        self.forwarders.clear()
        self.ssh = self.config = self.database = self.mode = None
        self.label = ''

    def connect_ssh(self, host, port, username, password, fingerprint):
        self.ssh = paramiko.SSHClient()
        self.ssh.load_system_host_keys()
        self.ssh.set_missing_host_key_policy(FingerprintPolicy(fingerprint))
        self.ssh.connect(host, port=port, username=username, password=password,
                         look_for_keys=False, allow_agent=False, timeout=10,
                         auth_timeout=15, banner_timeout=15)
        self.ssh.get_transport().set_keepalive(30)

    def endpoint(self, host, port):
        if not self.ssh:
            return host, port
        f = Forwarder(self.ssh.get_transport(), host, port)
        self.forwarders.append(f)
        return '127.0.0.1', f.server_address[1]

    def mysql(self, select_db=True):
        cfg = dict(self.config)
        if select_db:
            cfg['database'] = self.database
        return mysql.connector.connect(**cfg)

    def inspect(self):
        with self.mysql(False) as conn, conn.cursor() as cur:
            cur.execute('SELECT @@lower_case_table_names')
            insensitive = bool(cur.fetchone()[0])
            key = str.lower if insensitive else lambda x: x
            cur.execute('SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=%s', (self.database,))
            exists = any(key(row[0]) == key(self.database) for row in cur.fetchall())
            cur.execute('SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s', (self.database,))
            objects = {key(n): (n, t) for n, t in cur.fetchall()}
            cur.execute('SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s', (self.database,))
            columns = {}
            for name, col in cur.fetchall():
                columns.setdefault(key(name), set()).add(col.lower())
            present, missing, incompatible = [], [], []
            for name, required in TABLE_COLUMNS.items():
                if key(name) not in objects:
                    missing.append(name)
                else:
                    present.append(name)
                    if objects[key(name)][1] != 'BASE TABLE' or not set(required.lower().split()) <= columns.get(key(name), set()):
                        incompatible.append(name)
            other = [n for k, (n, _) in objects.items() if k not in {key(t) for t in TABLES}]
            counts = {}
            if exists and not missing and not incompatible:
                for name in ('ProductType', 'Software', 'Evaluation'):
                    cur.execute(f'SELECT COUNT(*) FROM {ident(self.database)}.{ident(name)}')
                    counts[name] = cur.fetchone()[0]
            return dict(exists=exists, present=present, missing=missing, incompatible=incompatible, other=other, counts=counts,
                        complete=exists and not missing and not incompatible)

    def prepare(self, action):
        status = self.inspect()
        if action == 'use':
            if not status['complete']:
                raise ValueError('Required project tables or columns are missing.')
            return
        if action not in ('create', 'reset'):
            raise ValueError('Unknown setup action.')
        if action == 'create' and (status['present'] or status['incompatible']):
            raise ValueError('Some project tables already exist. Use the reset option only after backing up your data.')
        if action == 'reset' and status['incompatible']:
            raise ValueError('Conflicting project-named objects or columns detected. Resolve these manually to avoid dropping unrelated objects.')
        db = ident(self.database)
        if not status['exists']:
            with self.mysql(False) as conn, conn.cursor() as cur:
                cur.execute(f'CREATE DATABASE IF NOT EXISTS {db}')
        statements = re.sub(r'^\s*--.*$', '', (ROOT / 'create_tables.sql').read_text(), flags=re.M).split(';')
        with self.mysql() as conn, conn.cursor() as cur:
            for statement in statements:
                sql = statement.strip()
                if not sql or (sql.upper().startswith('DROP ') and action != 'reset'):
                    continue
                cur.execute(sql)
            conn.commit()
        if not self.inspect()['complete']:
            raise ValueError('Schema setup is incomplete. Check database permissions and table definitions.')

    def mongo_documents(self, form, upload):
        mongo_host = form['mongo_host'].strip()
        if not mongo_host or any(ch in mongo_host for ch in '/@?#'):
            raise ValueError('Enter a MongoDB hostname or IP address, not a connection URI.')
        host, port = self.endpoint(mongo_host, int(form['mongo_port']))
        client = None
        try:
            client = MongoClient(host, port, username=form['mongo_user'] or None,
                                 password=form['mongo_password'] or None,
                                 authSource=form['mongo_auth'], directConnection=True,
                                 serverSelectionTimeoutMS=10000, connectTimeoutMS=10000)
            client.admin.command('ping')
            db = client[form['mongo_database']]
            if form['source'] == 'cleaned':
                docs = list(db['proj5540'].find({}, {'_id': 0}))
            else:
                if form['source'] == 'upload':
                    if not upload or not upload.filename:
                        raise ValueError('Choose a project.json file.')
                    raw = upload.read(64 * 1024 * 1024 + 1)
                elif form['source'] == 'server':
                    path = form['source_path'].strip()
                    if self.ssh:
                        with self.ssh.open_sftp() as sftp, sftp.open(path, 'rb') as f:
                            raw = f.read(64 * 1024 * 1024 + 1)
                    else:
                        with open(path, 'rb') as f:
                            raw = f.read(64 * 1024 * 1024 + 1)
                else:
                    raise ValueError('Choose a dataset source.')
                if len(raw) > 64 * 1024 * 1024:
                    raise ValueError('Dataset exceeds the 64 MB limit.')
                docs = clean_json(raw)
                # Store anonymized data only; do not overwrite original collections.
                stage = db['setup_' + uuid.uuid4().hex]
                try:
                    if docs:
                        stage.insert_many(docs)
                    docs = list(stage.find({}, {'_id': 0}))
                finally:
                    stage.drop()
            return validate_docs(docs)
        finally:
            if client is not None:
                client.close()
            if self.ssh:
                self.forwarders.pop().close()

    def import_documents(self, docs):
        with self.mysql() as conn, conn.cursor() as cur:
            try:
                types = {}
                for doc in docs:
                    category = doc['product_type']
                    if category not in types:
                        cur.execute('INSERT INTO ProductType (TypeName) VALUES (%s)', (category,))
                        types[category] = cur.lastrowid
                    cur.execute('INSERT INTO Software (Brand, TypeID) VALUES (%s,%s)', (doc['brand'], types[category]))
                    sid = cur.lastrowid
                    for score in doc['scores']:
                        cur.execute('INSERT INTO `User` (Email) VALUES (NULL)')
                        uid = cur.lastrowid
                        cur.execute('INSERT INTO Evaluation (UserID, SoftwareID, Friendliness, Price, Features, Accuracy) VALUES (%s,%s,%s,%s,%s,%s)',
                                    (uid, sid, *(score[k] for k in ('friendliness','price','features','accuracy'))))
                conn.commit()
            except Exception:
                conn.rollback()
                raise


def clean_json(raw):
    text = raw.decode('utf-8-sig')
    try:
        items = json.loads(text)
        if isinstance(items, dict):
            items = [items]
    except json.JSONDecodeError:
        items = [json.loads(line) for line in text.splitlines() if line.strip()]
    if not isinstance(items, list):
        raise ValueError('Expected a JSON array or newline-delimited JSON objects.')
    docs = []
    for doc in items:
        if not isinstance(doc, dict) or not isinstance(doc.get('brand'), str) or not isinstance(doc.get('product_type'), str) or not isinstance(doc.get('scores'), list):
            continue
        scores = []
        for i, score in enumerate(doc['scores'], 1):
            if not isinstance(score, dict):
                raise ValueError('Invalid score object in dataset.')
            scores.append(dict({k: score.get(k) for k in ('friendliness','price','features','accuracy')}, user_id=i))
        docs.append(dict(brand=doc['brand'], product_type=doc['product_type'], scores=scores))
    return validate_docs(docs)


def validate_docs(docs):
    if not docs:
        raise ValueError('No valid software documents found in the dataset.')
    for doc in docs:
        if not isinstance(doc.get('brand'), str) or not 0 < len(doc['brand']) <= 255 or not isinstance(doc.get('product_type'), str) or not 0 < len(doc['product_type']) <= 100 or not isinstance(doc.get('scores'), list):
            raise ValueError('Dataset has invalid software names, product types or scores.')
        for score in doc['scores']:
            if not isinstance(score, dict) or any(type(score.get(k)) is not int or not 1 <= score[k] <= 10 for k in ('friendliness','price','features','accuracy')):
                raise ValueError('Dataset contains a rating that is not an integer from 1 to 10.')
    return docs
