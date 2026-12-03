#!/usr/bin/env python3
"""Write authenticated Nexus consumer configuration for an ops user or a CI job."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import pwd
import shlex
import tempfile
from urllib.parse import quote, urlsplit
from xml.sax.saxutils import escape

parser = argparse.ArgumentParser()
parser.add_argument('--user', help='Configure the native home of this local account')
parser.add_argument('--directory', type=Path, help='Create portable configuration for a CI job')
parser.add_argument('--nexus-url', default='https://nexus.svc.internal.egon.top')
parser.add_argument('--username', default='cnpl-reader')
args = parser.parse_args()
if bool(args.user) == bool(args.directory):
    parser.error('choose exactly one of --user and --directory')
password = os.environ['CNPL_NEXUS_PASSWORD']
if not password:
    raise RuntimeError('CNPL_NEXUS_PASSWORD is empty')
url = args.nexus_url.rstrip('/')
parsed = urlsplit(url)
if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.path:
    raise RuntimeError('Nexus must be an HTTPS origin without credentials or a path')
account = pwd.getpwnam(args.user) if args.user else None
home = Path(account.pw_dir) if account else None
directory = home / '.config/cnpl-dependencies' if home else args.directory.resolve()
uid = account.pw_uid if account else os.getuid()
gid = account.pw_gid if account else os.getgid()
ca = '/etc/pki/tls/certs/ca-bundle.crt'
if not Path(ca).is_file():
    ca = '/etc/ssl/certs/ca-certificates.crt'
changed = False


def write(path, content):
    global changed
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chown(path.parent, uid, gid)
    data = content.encode()
    if path.is_file() and path.read_bytes() == data:
        if path.stat().st_mode & 0o777 != 0o600:
            path.chmod(0o600)
            changed = True
        os.chown(path, uid, gid)
        return
    if path.exists():
        old = path.read_bytes()
        backup = path.with_name(path.name + '.before-cnpl-' + hashlib.sha256(old).hexdigest()[:16])
        if not backup.exists():
            backup.write_bytes(old)
            backup.chmod(0o600)
            os.chown(backup, uid, gid)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temporary.write(data)
        temporary_path = Path(temporary.name)
    temporary_path.chmod(0o600)
    os.chown(temporary_path, uid, gid)
    temporary_path.replace(path)
    changed = True


def repo(name):
    return f'{url}/repository/{name}/'


auth_url = f'https://{quote(args.username, safe="")}:{quote(password, safe="")}@{parsed.netloc}'
xml_user = escape(args.username, {'"': '&quot;'})
xml_password = escape(password, {'"': '&quot;'})
configs = {}
configs['maven-settings.xml'] = f'''<settings xmlns="http://maven.apache.org/SETTINGS/1.2.0">
  <mirrors><mirror><id>cnpl-nexus</id><mirrorOf>*</mirrorOf><url>{repo('maven-public')}</url></mirror></mirrors>
  <servers><server><id>cnpl-nexus</id><username>{xml_user}</username><password>{xml_password}</password></server></servers>
</settings>
'''
basic = base64.b64encode(f'{args.username}:{password}'.encode()).decode()
configs['npmrc'] = f'''registry={repo('npm-public')}
strict-ssl=true
replace-registry-host=always
cafile={ca}
//{parsed.netloc}/repository/npm-public/:_auth={basic}
'''
configs['pip.conf'] = f'''[global]
index-url = {auth_url}/repository/pypi-public/simple/
cert = {ca}
disable-pip-version-check = true
'''
configs['NuGet.Config'] = f'''<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <packageSources><clear /><add key="cnpl-nexus" value="{repo('nuget-group')}index.json" protocolVersion="3" /></packageSources>
  <packageSourceCredentials><cnpl-nexus><add key="Username" value="{xml_user}" /><add key="ClearTextPassword" value="{xml_password}" /></cnpl-nexus></packageSourceCredentials>
</configuration>
'''
configs['credentials.json'] = json.dumps({'url': repo('maven-public'), 'username': args.username, 'password': password}) + '\n'
configs['netrc'] = f'machine {parsed.hostname}\nlogin {args.username}\npassword {password}\n'
configs['yarnrc'] = f'registry "{repo("npm-public")}"\ncafile "{ca}"\nstrict-ssl true\n'
configs['yarnrc.yml'] = f'''npmRegistryServer: {json.dumps(repo('npm-public'))}
npmAlwaysAuth: true
npmAuthIdent: {json.dumps(args.username + ':' + password)}
enableStrictSsl: true
httpsCaFilePath: {json.dumps(ca)}
'''
configs['gemrc'] = f'---\n:sources:\n- {auth_url}/repository/rubygems-public/\n:ssl_verify_mode: 1\n:ssl_ca_cert: {ca}\n'
configs['bundle-config'] = f'''---
BUNDLE_MIRROR__HTTPS://RUBYGEMS__ORG/: {json.dumps(auth_url + '/repository/rubygems-public/')}
BUNDLE_SSL_CA_CERT: {json.dumps(ca)}
'''
configs['ansible.cfg'] = f'''[galaxy]
server_list = cnpl
[galaxy_server.cnpl]
url = {repo('ansible-galaxy-public')}
token = {basic}
validate_certs = true
'''
# Register callbacks before settings and build scripts can introduce repositories.
configs['nexus.init.gradle'] = r'''import groovy.json.JsonSlurper
import org.gradle.api.artifacts.repositories.MavenArtifactRepository

def configPath = System.getenv('CNPL_DEPENDENCIES_CONFIG') ?: new File(System.getProperty('user.home'), '.config/cnpl-dependencies/credentials.json').path
def nexus = new JsonSlurper().parse(new File(configPath))
def useNexus = { repositories ->
    repositories.all { repository ->
        if (repository instanceof MavenArtifactRepository) {
            repository.url = nexus.url
            repository.credentials {
                username = nexus.username
                password = nexus.password
            }
        } else {
            repositories.remove(repository)
        }
    }
    repositories.maven {
        name = 'cnplNexus'
        url = nexus.url
        credentials {
            username = nexus.username
            password = nexus.password
        }
    }
}
gradle.beforeSettings { settings ->
    useNexus(settings.pluginManagement.repositories)
    useNexus(settings.buildscript.repositories)
    useNexus(settings.dependencyResolutionManagement.repositories)
}
gradle.beforeProject { project ->
    useNexus(project.buildscript.repositories)
    useNexus(project.repositories)
}
'''
if not home:
    write(directory / 'gradle/init.d/cnpl-nexus.init.gradle', configs['nexus.init.gradle'])
    gradle_host = parsed.hostname.lower().replace('.', '_')
    gradle_user = ''.join(f'\\u{ord(char):04x}' for char in args.username)
    gradle_password = ''.join(f'\\u{ord(char):04x}' for char in password)
    write(
        directory / 'gradle/gradle.properties',
        f'systemProp.gradle.{gradle_host}.wrapperUser={gradle_user}\n'
        f'systemProp.gradle.{gradle_host}.wrapperPassword={gradle_password}\n',
    )
for name, content in configs.items():
    write(directory / name, content)
variables = {
    'CNPL_DEPENDENCIES_CONFIG': str(directory / 'credentials.json'),
    'CNPL_MAVEN_SETTINGS': str(directory / 'maven-settings.xml'),
    'CNPL_GRADLE_INIT': str(directory / 'nexus.init.gradle'),
    'CNPL_NUGET_CONFIG': str(directory / 'NuGet.Config'),
    'MAVEN_ARGS': '-s ' + shlex.quote(str(directory / 'maven-settings.xml')),
    'NPM_CONFIG_REGISTRY': repo('npm-public'),
    'NPM_CONFIG_USERCONFIG': str(directory / 'npmrc'),
    'PIP_CONFIG_FILE': str(directory / 'pip.conf'),
    'PIP_INDEX_URL': auth_url + '/repository/pypi-public/simple/',
    'PIP_EXTRA_INDEX_URL': '',
    'NETRC': str(directory / 'netrc'),
    'GOAUTH': 'netrc',
    'GOPROXY': repo('golang-public'),
    'GOSUMDB': 'sum.golang.org ' + repo('golang-sumdb'),
    'GONOPROXY': 'none',
    'GEMRC': str(directory / 'gemrc'),
    'BUNDLE_USER_CONFIG': str(directory / 'bundle-config'),
    'YARN_NPM_REGISTRY_SERVER': repo('npm-public'),
    'YARN_NPM_AUTH_IDENT': args.username + ':' + password,
    'YARN_NPM_ALWAYS_AUTH': 'true',
    'YARN_HTTPS_CA_FILE_PATH': ca,
    'ANSIBLE_GALAXY_SERVER_LIST': 'cnpl',
    'ANSIBLE_GALAXY_SERVER_CNPL_URL': repo('ansible-galaxy-public'),
    'ANSIBLE_GALAXY_SERVER_CNPL_TOKEN': basic,
    'CNPL_GALAXY_TOKEN': basic,
    'CNPL_GALAXY_SERVER': repo('ansible-galaxy-public'),
    'NODE_EXTRA_CA_CERTS': ca,
    'REQUESTS_CA_BUNDLE': ca,
    'SSL_CERT_FILE': ca,
}
if not home:
    variables['GRADLE_USER_HOME'] = str(directory / 'gradle')
write(directory / 'env.sh', ''.join(f'export {key}={shlex.quote(value)}\n' for key, value in variables.items()))
directory.chmod(0o700)
if home:
    destinations = {
        '.m2/settings.xml': 'maven-settings.xml', '.npmrc': 'npmrc', '.config/pip/pip.conf': 'pip.conf',
        '.nuget/NuGet/NuGet.Config': 'NuGet.Config', '.config/NuGet/NuGet.Config': 'NuGet.Config',
        '.gradle/init.d/cnpl-nexus.init.gradle': 'nexus.init.gradle', '.gemrc': 'gemrc',
        '.bundle/config': 'bundle-config', '.yarnrc': 'yarnrc', '.yarnrc.yml': 'yarnrc.yml',
    }
    for destination, name in destinations.items():
        write(home / destination, configs[name])
print(json.dumps({'changed': changed, 'directory': str(directory), 'nexus': parsed.hostname}))
