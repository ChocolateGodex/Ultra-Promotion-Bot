import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cryptography.fernet import Fernet
import main


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)
        self.constants=patch.multiple(main,BOT_TOKEN='',ADMIN_ID='',API_ID='',API_HASH='',SESSION_ENCRYPTION_KEY='')
        self.constants.start()
    def tearDown(self):
        self.constants.stop();self.tmp.cleanup()
    def setup(self,key=''):
        with patch('main.getpass.getpass',side_effect=['123456:token','secret-api-hash',key]),patch('builtins.input',side_effect=['42','111']):
            return main.get_configuration(self.path,setup=True)

    def test_setup_generates_private_key_and_persists(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            config=self.setup()
        self.assertEqual(config[:4],('123456:token',42,111,'secret-api-hash'))
        self.assertEqual(main.get_configuration(self.path),config)
        self.assertEqual((self.path/'config.json').stat().st_mode & 0o777,0o600)
        self.assertNotIn('123456:token',output.getvalue())
        self.assertNotIn('secret-api-hash',output.getvalue())
        self.assertNotIn(config[4],output.getvalue())
        Fernet(config[4].encode())

    def test_constants_are_sufficient_and_stable_key_persists(self):
        with patch.multiple(main,BOT_TOKEN='123456:abc',ADMIN_ID='77',API_ID='99',API_HASH='secret'):
            first=main.get_configuration(self.path)
            second=main.get_configuration(self.path)
        self.assertEqual(first,second)
        saved=json.loads((self.path/'config.json').read_text())
        self.assertEqual(set(saved),{'session_encryption_key'})

    def test_environment_variables_are_not_used(self):
        with patch.dict(os.environ,{'BOT_TOKEN':'123456:env','ADMIN_ID':'42','API_ID':'123','API_HASH':'abc','SESSION_ENCRYPTION_KEY':Fernet.generate_key().decode()},clear=True):
            with self.assertRaises(SystemExit):main.get_configuration(self.path)
        self.assertFalse((self.path/'config.json').exists())

    def test_existing_database_requires_and_verifies_original_key(self):
        old=Fernet.generate_key().decode();wrong=Fernet.generate_key().decode()
        st=main.Store(self.path/'ultra.sqlite3',old);st.put_account(5,'Name','private-session');st.db.close()
        with self.assertRaises(SystemExit):self.setup()
        self.assertFalse((self.path/'config.json').exists())
        with self.assertRaises(SystemExit):self.setup(wrong)
        self.assertFalse((self.path/'config.json').exists())
        conf=self.setup(old)
        reopened=main.Store(self.path/'ultra.sqlite3',conf[4])
        self.assertEqual(reopened.account(5)['session'],'private-session');reopened.db.close()

    def test_wizard_reuses_saved_key_when_reconfigured(self):
        first=self.setup()
        with patch('main.getpass.getpass',side_effect=['','']),patch('builtins.input',side_effect=['','']):
            second=main.get_configuration(self.path,setup=True)
        self.assertEqual(first,second)

    def test_invalid_input_and_corrupt_config_are_not_overwritten(self):
        with patch('main.getpass.getpass',side_effect=['test','hash','']),patch('builtins.input',side_effect=['0','99']):
            with self.assertRaises(SystemExit):main.get_configuration(self.path,setup=True)
        self.assertFalse((self.path/'config.json').exists())
        f=self.path/'config.json';f.write_text('{oops')
        with self.assertRaises(SystemExit):main.get_configuration(self.path)
        self.assertEqual(f.read_text(),'{oops')

    def test_startup_constructs_handlers_and_uses_no_network(self):
        self.setup()
        with patch.object(main,'DATA_DIR',str(self.path)),patch.object(main.sys,'argv',['main.py']),patch('telegram.ext.Application.run_polling') as run:
            main.main()
        run.assert_called_once()
        self.assertTrue((self.path/'ultra.sqlite3').exists())

    def test_all_application_code_is_single_file(self):
        for name in ('accounts.py','store.py','scheduler.py'):
            self.assertFalse(Path(main.__file__).with_name(name).exists())
        self.assertTrue(all(hasattr(main,name) for name in ('Store','AccountManager','Scheduler','Bot')))


class DocumentTests(unittest.IsolatedAsyncioTestCase):
    async def test_uploaded_group_file_uses_database_directory_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as d:
            st=main.Store(Path(d)/'ultra.sqlite3',Fernet.generate_key().decode())
            bot=main.Bot(st,None,42);bot.state='groups';seen=[]
            async def download(custom_path):
                seen.append(Path(custom_path));Path(custom_path).write_text('@approved_group\n')
            doc=SimpleNamespace(file_name='groups.txt',file_size=20,get_file=AsyncMock(return_value=SimpleNamespace(download_to_drive=download)))
            msg=SimpleNamespace(document=doc,reply_text=AsyncMock())
            update=SimpleNamespace(effective_user=SimpleNamespace(id=42),effective_chat=SimpleNamespace(type='private'),message=msg)
            await bot.document(update,SimpleNamespace())
            self.assertEqual(st.groups()[0]['link'],'@approved_group')
            self.assertEqual(seen[0].parent.parent,Path(d))
            self.assertFalse(seen[0].exists())
            st.db.close()

if __name__=='__main__':unittest.main()
