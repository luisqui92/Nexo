import unittest
from nexo_api.simulated_provider import simulate


class SimulatedProvider(unittest.TestCase):
    def test_units_and_limits(self):
        text='Cliente solicita jardín.'
        result,i,o=simulate(text,{'inputLimit':1000,'outputLimit':1000})
        self.assertEqual(i,len(text.encode('utf-8')))
        self.assertEqual(o,len(result['summary'].encode('utf-8')))
        self.assertTrue(result['summary'].startswith('Prueba local'))
        with self.assertRaises(ValueError):
            simulate(text,{'inputLimit':1,'outputLimit':1000})
        with self.assertRaises(ValueError):
            simulate(text,{'inputLimit':1000,'outputLimit':1})
