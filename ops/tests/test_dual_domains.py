import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import domain_bindings as bindings
import nginx_setup as nx


class DualDomains(unittest.TestCase):
    def test_agent_bootstrap_and_admin_path_separation(self):
        text = bindings.agent_server('agent.example.com',19281,False,managed=False)
        self.assertIn('if ($ssl_client_verify != SUCCESS)',text.split('location = /api/agent {')[1].split('proxy_pass')[0])
        self.assertIn('location / { return 404; }',text)
        self.assertNotIn('/api/admin',text)
        for path in ('script','claim','certificate'):
            block=text.split('location = /api/enroll/'+path+' {')[1].split('}')[0]
            self.assertIn('proxy_set_header Host agent.example.com;',block)
            self.assertNotIn('ssl_client_verify',block)

    def test_domain_must_be_different_and_dns_only(self):
        with self.assertRaises(ValueError):
            bindings.domains('Monitor.example.com','monitor.example.com')
        for ip in ['104.16.1.2','2606:4700::1']:
            with patch.object(nx,'resolved',return_value={'203.0.113.1',ip}), self.assertRaisesRegex(ValueError,'仅 DNS'):
                nx.verify_direct_dns('agent.example.com')
