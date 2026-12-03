import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'webapp'))
from connection import clean_json, ident, TABLES
import app as web

class Logic(unittest.TestCase):
    def test_clean_array(self):
        data = b'[{"brand":"A","product_type":"Chatbot","scores":[{"email":"private@example.com","friendliness":8,"price":9,"features":7,"accuracy":10}]}]'
        doc = clean_json(data)[0]
        self.assertEqual(doc['scores'][0]['user_id'], 1)
        self.assertNotIn('email', doc['scores'][0])
    def test_bad_scores(self):
        with self.assertRaises(ValueError):
            clean_json(b'{"brand":"A","product_type":"B","scores":[{"price":100}]}')
    def test_identifier(self):
        self.assertEqual(ident('u06'), '`u06`')
        with self.assertRaises(ValueError): ident('x; DROP TABLE User')
        self.assertEqual(len(TABLES), 10)

class Routes(unittest.TestCase):
    def setUp(self):
        web.state.close()
        web.app.config['TESTING'] = True
        self.client = web.app.test_client()
    def tearDown(self):
        web.state.close()
    def test_direct_connection_wizard(self):
        self.assertEqual(self.client.get('/').location, '/connect')
        self.assertEqual(self.client.get('/rankings').location, '/connect')
        self.assertEqual(self.client.get('/connect').status_code, 200)
        self.assertEqual(self.client.post('/connect', data={}).status_code, 400)
        self.assertEqual(self.client.get('/connect', headers={'Host':'example.com'}).status_code, 400)
    def test_disconnect_returns_to_connection_wizard(self):
        self.client.get('/connect')
        with self.client.session_transaction() as sess: token = sess['csrf']
        web.state.ready = True
        response = self.client.post('/disconnect', data={'csrf':token})
        self.assertEqual(response.location, '/connect')
        self.assertFalse(web.state.ready)
    def test_use_existing(self):
        web.state.config = {'host':'test'}
        web.state.database = 'testdb'
        status = dict(exists=True, present=TABLES, missing=[], incompatible=[], other=[], counts={}, complete=True)
        with patch.object(web.state,'inspect',return_value=status), patch.object(web.state,'prepare') as prepare, patch.object(web.state,'mongo_documents') as mongo:
            self.assertEqual(self.client.get('/schema').status_code, 200)
            with self.client.session_transaction() as sess: token = sess['csrf']
            response = self.client.post('/schema', data={'csrf':token,'action':'use'})
            self.assertEqual(response.status_code,302)
            prepare.assert_called_once_with('use')
            mongo.assert_not_called()
            self.assertTrue(web.state.ready)
    def test_reset_confirmation(self):
        web.state.config = {'host':'test'}
        web.state.database = 'testdb'
        status = dict(exists=True, present=TABLES, missing=[], incompatible=[], other=[], counts={}, complete=True)
        with patch.object(web.state,'inspect',return_value=status), patch.object(web.state,'prepare') as prepare:
            self.client.get('/schema')
            with self.client.session_transaction() as sess: token = sess['csrf']
            response = self.client.post('/schema',data={'csrf':token,'action':'reset','confirm':'wrong'})
            self.assertEqual(response.status_code,200)
            prepare.assert_not_called()
            self.assertFalse(web.state.ready)
