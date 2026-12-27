import os
import unittest
from unittest.mock import patch

from agentdesk.client import Client, ClientError


@patch.dict(os.environ, {"AGENTDESK_URL": "https://other.example", "WORK_TOKEN": "ad_" + "a" * 43}, clear=True)
class ProfileTests(unittest.TestCase):
    def test_profile_url_takes_precedence_over_global_url(self):
        profile = {"url": "https://work.example", "token_env": "WORK_TOKEN"}
        with patch("agentdesk.client.get_profiles", return_value={"work": profile}):
            self.assertEqual(Client(profile="work").base, profile["url"])

    def test_incomplete_profile_does_not_fall_back_to_global_url(self):
        with patch("agentdesk.client.get_profiles", return_value={"work": {"token_env": "WORK_TOKEN"}}):
            with self.assertRaises(ClientError):
                Client(profile="work")
