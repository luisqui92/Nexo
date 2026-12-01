"""Versioned CRM contract and tenant isolation."""
import unittest
from urllib.parse import urlencode

import server
import test_flows as flows
from test_flows import request
import test_marketplace as fixtures


class CRMPagination(unittest.TestCase):
    # Reuse fixture methods without subclassing or re-running its existing tests.
    signup = fixtures.MarketplaceFlow.signup
    create = fixtures.MarketplaceFlow.create
    upload = fixtures.MarketplaceFlow.upload

    def setUp(self):
        fixtures.MarketplaceFlow.setUp(self)

    def get_page(self, kind, cookie, **query):
        return request('GET', '/api/v2/crm/' + kind + '?' + urlencode(query), cookie=cookie)

    def test_keyset_pages_are_complete_and_do_not_change_legacy_contract(self):
        ids = set()
        for n in range(5):
            c = self.create('clients', {'name': f'Cliente {n}', 'role':'Comprador', 'currency':'USD'}, self.ic)
            ids.add(c['id'])
        seen = []
        after = ''
        while True:
            r = self.get_page('clients', self.ic, limit=2, after=after)
            self.assertEqual(r['status'], 200, r)
            data = r['data']
            self.assertLessEqual(len(data['items']), 2)
            seen.extend(x['id'] for x in data['items'])
            if not data['nextCursor']:
                break
            self.assertNotEqual(after, data['nextCursor'])
            after = data['nextCursor']
            self.assertLessEqual(len(seen), len(ids))
        self.assertEqual(seen, sorted(ids))
        self.assertEqual({x['id'] for x in request('GET','/api/clients',cookie=self.ic)['data']}, ids)

    def test_workspace_and_advisor_access_before_pagination(self):
        teammate = request('POST','/api/users',{'name':'Asesor A','username':'advisor-a','password':'test-password-123'},cookie=self.ac)['data']
        login = request('POST','/api/auth/login',{'username':'advisor-a','password':'test-password-123'},cookie='')
        cookie = next(v.split(';')[0] for k,v in login['headers'] if k=='Set-Cookie')
        own = self.create('clients',{'name':'Asignado','role':'Comprador','currency':'USD','advisorId':teammate['id']},self.ac)
        self.create('clients',{'name':'Sin asignar','role':'Comprador','currency':'USD'},self.ac)
        prop = self.create('properties',{'title':'Asignada','zone':'Centro','operation':'Venta','currency':'USD','price':123,'status':'Disponible','advisorIds':[teammate['id']]},self.ac)
        self.assertEqual([x['id'] for x in self.get_page('clients',cookie,limit=1)['data']['items']], [own['id']])
        self.assertEqual([x['id'] for x in self.get_page('properties',cookie)['data']['items']], [prop['id']])
        self.assertEqual(self.get_page('properties',self.oc)['data']['items'], [])
        self.assertEqual([x['id'] for x in self.get_page('properties',self.ic)['data']['items']], [self.prop['id']])
        self.assertEqual(self.get_page('properties',self.admin_cookie)['data']['items'], [])

    def test_rejects_untrusted_parameters_and_anonymous_access(self):
        for query in ('limit=0','limit=101','limit=-1','limit=1&limit=2','after=%27','workspaceId=legacy'):
            self.assertEqual(request('GET','/api/v2/crm/clients?'+query,cookie=self.ic)['status'],400)
        self.assertEqual(request('GET','/api/v2/crm/clients',cookie='')['status'],401)
        self.assertEqual(request('GET','/api/v2/crm/transcription_jobs',cookie=self.ic)['status'],404)
