import json
from pathlib import Path
import shlex
import subprocess
import unittest
from unittest.mock import patch

from lib.cmd import CommandError, kubectl_cmd, run_cmd, ssh_cmd
from lib.paths import PveprodPaths


class CommandsTest(unittest.TestCase):
    def test_preview_cannot_execute_and_redacts_sensitive_args(self):
        with patch('lib.cmd.subprocess.run', side_effect=AssertionError('must not execute')):
            result = run_cmd(['tool', '--token', 'MY_TOKEN', '--password=MY_PASSWORD',
                              '--header', 'Authorization: Bearer MY_TOKEN', 'https://user:MY_SECRET@example.invalid',
                              'positional-MY_PRIVATE'], dry_run=True, sensitive_values=['MY_PRIVATE'])
        preview = result.stdout + repr(result.args)
        for secret in ('MY_TOKEN', 'MY_PASSWORD', 'MY_SECRET', 'MY_PRIVATE'):
            self.assertNotIn(secret, preview)
        self.assertTrue(json.loads(result.stdout)['dry_run'])

    def test_argv_input_timeout_and_environment_are_explicit(self):
        completed = subprocess.CompletedProcess([], 0, 'data', '')
        with patch('lib.cmd.subprocess.run', return_value=completed) as execute:
            self.assertIs(run_cmd(['fixture', 'literal; $(never-shell)'], timeout=7, input='stdin', env={'CNPL_FIXTURE': 'yes'}), completed)
        args, kwargs = execute.call_args
        self.assertEqual(args[0][1], 'literal; $(never-shell)')
        self.assertEqual(kwargs['timeout'], 7)
        self.assertEqual(kwargs['input'], 'stdin')
        self.assertEqual(kwargs['env']['CNPL_FIXTURE'], 'yes')
        self.assertNotIn('shell', kwargs)

    def test_attached_header_credentials_and_remote_argv_are_redacted(self):
        for arguments in (['--header=Authorization: Bearer PRIVATE_FIXTURE'],
                          ['-HAuthorization: Bearer PRIVATE_FIXTURE'],
                          ['-uPRIVATE_FIXTURE'], ['--user=PRIVATE_FIXTURE']):
            with self.subTest(arguments=arguments), patch('lib.cmd.subprocess.run', side_effect=AssertionError):
                self.assertNotIn('PRIVATE_FIXTURE', run_cmd(['tool', *arguments], dry_run=True).stdout)
                self.assertNotIn('PRIVATE_FIXTURE', ssh_cmd('ops@example.invalid', ['tool', *arguments], dry_run=True).stdout)

    def test_all_failure_paths_discard_secret_outputs_and_exception_chain(self):
        cases = [subprocess.CompletedProcess([], 9, 'TOKEN', 'PASSWORD'),
                 subprocess.TimeoutExpired(['command', 'TOKEN'], 1, output='PASSWORD'),
                 OSError('TOKEN PASSWORD')]
        for case in cases:
            with self.subTest(case=type(case).__name__):
                kwargs = {'side_effect': case} if isinstance(case, Exception) else {'return_value': case}
                with patch('lib.cmd.subprocess.run', **kwargs), self.assertRaises(CommandError) as caught:
                    run_cmd(['command', 'TOKEN'])
                self.assertNotIn('TOKEN', str(caught.exception))
                self.assertNotIn('PASSWORD', str(caught.exception))
                self.assertTrue(caught.exception.__suppress_context__)

    def test_kubectl_uses_configured_path_including_preview(self):
        paths = PveprodPaths.from_env({'CNPL_KUBECONFIG': '/synthetic/config'})
        with patch('lib.cmd.subprocess.run', side_effect=AssertionError('must not execute')):
            argv = json.loads(kubectl_cmd(['get', 'nodes'], paths=paths, dry_run=True).stdout)['argv']
        self.assertEqual(argv[:3], ['kubectl', '--kubeconfig', '/synthetic/config'])
        self.assertEqual(argv[-2:], ['get', 'nodes'])

    def test_ssh_quotes_each_remote_argument_and_rejects_option_host(self):
        with patch('lib.cmd.run_cmd') as execute:
            ssh_cmd('ops@example.invalid', ['printf', '%s', 'literal; $(touch /never)'])
        self.assertEqual(shlex.split(execute.call_args.args[0][-1]), ['printf', '%s', 'literal; $(touch /never)'])
        with self.assertRaises(ValueError):
            ssh_cmd('-oProxyCommand=bad', ['true'])

    def test_shell_strings_and_unbounded_timeouts_are_rejected(self):
        with self.assertRaises(ValueError):
            run_cmd('echo unsafe')
        for timeout in (0, -1, float('inf')):
            with self.assertRaises(ValueError):
                run_cmd(['true'], timeout=timeout)
