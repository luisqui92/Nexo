import unittest
from nexo_api.private_service import config

class PrivateServiceConfig(unittest.TestCase):
    def test_private_only(self):
        env={'NEXO_CORE_DSN':'dbname=nexo_core user=nexo_api_runtime',
             'NEXO_CORE_DATABASE':'nexo_core','NEXO_CORE_GATE':'a'*32}
        self.assertEqual(config(env)[-1],4)
        for patch in ({'NEXO_DEPLOYMENT':'1'},{'NEXO_MAINTENANCE_DSN':'secret'},
                      {'OPENAI_API_KEY':'secret'},{'NEXO_CORE_GATE':'short'},
                      {'NEXO_CORE_POOL_SIZE':'9'},{'NEXO_CORE_DATABASE':'postgres'}):
            with self.subTest(patch=tuple(patch)),self.assertRaises(ValueError):
                config({**env,**patch})
