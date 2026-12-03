"""Focused regressions for permission handoff and the computer-use protocol."""
import base64
import importlib.machinery
import importlib.util
from pathlib import Path
import struct
import unittest
from unittest.mock import Mock, patch

root = Path(__file__).resolve().parents[1]
source = root / 'pkgs/arche-agent-desktop/arche-agent-desktop'
loader = importlib.machinery.SourceFileLoader('agent_desktop', str(source))
spec = importlib.util.spec_from_loader(loader.name, loader)
desktop = importlib.util.module_from_spec(spec)
loader.exec_module(desktop)


class DesktopTest(unittest.TestCase):
    def setUp(self):
        self.session = desktop.Session(Path('/tmp/example'),
                                       {'name': 'Example', 'network': False, 'project': None})
        self.session.capture = Mock(return_value=b'png')
        self.session.start_vnc = Mock(return_value=Mock())
        self.session.input = Mock()

    def test_observer_lease_preserves_pending_agent_input(self):
        frame = self.session.agent_request({'op': 'observe'})
        lease = self.session.open_viewer('watch')
        self.assertEqual(base64.b64decode(frame['image']), b'png')
        self.assertEqual(self.session.status()['control'], 'agent')
        self.assertEqual(frame['frame'], self.session.frame)
        with patch.object(desktop, 'stop_process'):
            self.session.close_viewer('watch', lease)
        self.assertEqual(frame['frame'], self.session.frame)

    def test_controller_invalidates_old_frames_and_park_on_disconnect(self):
        frame = self.session.agent_request({'op': 'observe'})['frame']
        lease = self.session.open_viewer('control')
        self.assertEqual(self.session.status()['control'], 'owner')
        with self.assertRaisesRegex(desktop.DesktopError, 'paused'):
            self.session.agent_request({'op': 'click', 'frame': frame, 'x': 1, 'y': 1})
        with patch.object(desktop, 'stop_process'):
            self.session.close_viewer('control', lease)
        self.assertEqual(self.session.status()['control'], 'parked')
        with patch.object(desktop, 'input_connection', return_value=Mock()):
            self.session.owner_request({'op': 'hand-back'})
        with self.assertRaisesRegex(desktop.DesktopError, 'fresh_frame_required'):
            self.session.agent_request({'op': 'click', 'frame': frame, 'x': 1, 'y': 1})
        frame = self.session.agent_request({'op': 'observe'})['frame']
        with patch.object(desktop, 'packet_barrier') as send:
            self.session.agent_request({'op': 'click', 'frame': frame, 'x': 1, 'y': 1})
        send.assert_called_once()
        with self.assertRaisesRegex(desktop.DesktopError, 'fresh_frame_required'):
            self.session.agent_request({'op': 'click', 'frame': frame, 'x': 1, 'y': 1})

    def test_watch_uses_server_side_input_disable(self):
        self.session.output = 'HEADLESS-1'
        self.session.start_vnc = desktop.Session.start_vnc.__get__(self.session)
        with patch.object(desktop.subprocess, 'Popen') as spawn, patch.object(desktop, 'wait_until'):
            self.session.start_vnc('watch-123')
            self.assertIn('-d', spawn.call_args.args[0])
            self.assertIn('-R', spawn.call_args.args[0])
            self.assertEqual(spawn.call_args.args[0][-1], 'unix:/tmp/example/watch-123.sock')

    def test_raw_fence_accepts_server_expanded_damage(self):
        # NeatVNC can align damage to a tile larger than the requested pixel.
        frame = b'\0\0\0\x01' + struct.pack('>HHHHi', 0, 0, 32, 32, 0) + bytes(32 * 32 * 4)
        connection = Mock()
        connection.recv.side_effect = iter((frame[:1], frame[1:4], frame[4:16], frame[16:]))
        desktop.packet_barrier(connection, b'event')
        self.assertTrue(connection.sendall.call_args.args[0].startswith(b'event'))

    def test_network_mode_uses_private_namespace_and_disables_forwarding(self):
        offline = self.session.sandbox(['true'], False)
        self.assertEqual(offline[0], 'bwrap')
        self.assertNotIn('--share-net', offline)
        self.session.settings['network'] = True
        online = self.session.sandbox(['true'], False)
        self.assertEqual(online[0], 'pasta')
        self.assertIn('--no-map-gw', online)
        for option in ('-t', '-u', '-T', '-U'):
            self.assertEqual(online[online.index(option) + 1], 'none')
        self.assertIn('--share-net', online)
        self.assertIn('/tmp/example/resolv.conf', online)

    def test_pointer_validation(self):
        with self.assertRaisesRegex(desktop.DesktopError, 'outside'):
            desktop.pointer_packets({'op': 'click', 'x': desktop.WIDTH, 'y': 0})
        self.assertEqual(
            desktop.pointer_packets({'op': 'click', 'x': 10, 'y': 20, 'button': 'right'}),
            struct.pack('>BBHHBBHH', 5, 4, 10, 20, 5, 0, 10, 20))


if __name__ == '__main__':
    unittest.main()
