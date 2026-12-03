import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wren_units as units


class UnitNames(unittest.TestCase):
    def test_storage_id_to_unit(self):
        self.assertEqual(units.node_unit_name('vistart-probe-agent'), 'wren-agent')
        self.assertEqual(units.node_unit_name('vistart-probe-test-agent-0123456789abcdef'),
                         'wren-agent-test-0123456789abcdef')
        with self.assertRaises(ValueError):
            units.node_unit_name('vistart-probe-agent-other')

    @unittest.skipUnless(os.geteuid() == 0, 'unit files must be owned by root')
    def test_failed_start_restores_unit_and_certificate_dropin(self):
        from subprocess import CalledProcessError, CompletedProcess
        with tempfile.TemporaryDirectory(dir='/srv') as tmp:
            base = Path(tmp)
            old = base/'original.service'
            new = base/'wren.service'
            drop = base/'original.service.d'
            drop.mkdir()
            (drop/'tls.conf').write_text('[Service]\n')
            payload = base/'old'
            exe = base/'wren'
            raw = f'[Service]\nExecStart={payload} -web\n'
            old.write_text(raw)
            def ctl(*args, check=True):
                if args == ('start', new.name):
                    raise CalledProcessError(1, args)
                return CompletedProcess(args, 0)
            with patch.object(units, 'UNIT_DIR', base), patch.object(units, 'loaded', return_value=False), patch.object(units, 'unit_ctl', side_effect=ctl):
                with self.assertRaises(CalledProcessError):
                    units.migrate_unit('original', 'wren', payload, exe, '-web')
                self.assertEqual(old.read_text(), raw)
                self.assertFalse(old.is_symlink())
                self.assertFalse(new.exists())
                self.assertTrue((drop/'tls.conf').is_file())
                new.write_text('[Service]\nExecStart=/usr/bin/true\n')
                with self.assertRaises(ValueError):
                    units.migrate_unit('original', 'wren', payload, exe, '-web')
                self.assertEqual(new.read_text(), '[Service]\nExecStart=/usr/bin/true\n')

    @unittest.skipUnless(os.geteuid() == 0, 'program directories must be owned by root')
    def test_program_move_is_reversible_and_never_merges_directories(self):
        from subprocess import CompletedProcess
        with tempfile.TemporaryDirectory(dir='/srv') as tmp:
            parent = Path(tmp)
            old, new = parent/'original', parent/'wren'
            old.mkdir()
            (old/'program').write_text('managed')
            unit = parent/'wren.service'
            raw = f'[Service]\nWorkingDirectory={old}\nExecStart={old}/program\n'
            unit.write_text(raw)
            with patch.object(units, 'unit_ctl', return_value=CompletedProcess([], 0)) as ctl:
                new.mkdir()
                with self.assertRaises(ValueError), units.relocate_program(old, new, unit):
                    self.fail('occupied destination accepted')
                ctl.assert_not_called()
                new.rmdir()
                with self.assertRaisesRegex(RuntimeError, 'registration failed'):
                    with units.relocate_program(old, new, unit):
                        self.assertEqual(old.resolve(), new)
                        self.assertIn(f'ExecStart={new}/program', unit.read_text())
                        raise RuntimeError('registration failed')
                self.assertFalse(old.is_symlink())
                self.assertFalse(new.exists())
                self.assertEqual(unit.read_text(), raw)
                with units.relocate_program(old, new, unit):
                    pass
                self.assertEqual((new/'program').read_text(), 'managed')
                self.assertEqual(old.resolve(), new)
