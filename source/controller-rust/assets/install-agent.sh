#!/bin/sh
set -eu
umask 077
[ "$(id -u)" = 0 ]
sh ./agent-platform.sh prepare >/dev/null
probe_ssh_user=__SSH_USER__
# The global lock also serializes edits to shared SSH authorized_keys and YJnode.
exec 8>/run/wren-node.lock
flock -n 8 || exit 1
exec 9>/run/YJnode.lock
flock -x 9
python3 - "$probe_ssh_user" <<'PY'
import os,sys,json,pwd,pathlib,tempfile,stat,subprocess,time,hashlib,shutil,re,fcntl
# __WREN_UNITS__
# __DIRECT_IDENTITY__
user=pwd.getpwnam(sys.argv[1])
base='vistart-probe-agent'
config=json.loads(pathlib.Path('config.json').read_text())
recovery=' '.join(pathlib.Path('recovery-public').read_text().split()[:2])
suffix=hashlib.sha256((config['node_id']+' '+recovery).encode()).hexdigest()[:16]
def matches(folder):
    meta=folder/'management.json'
    if not meta.exists():return False
    st=meta.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid or st.st_mode&0o022 or st.st_size>16384:
        raise ValueError('unsafe instance metadata')
    m=json.loads(meta.read_bytes())
    return m.get('node_id')==config['node_id'] and m.get('recovery_public')==recovery
def occupied(name):
    return any(path.exists() or path.is_symlink() for path in
               (pathlib.Path('/opt')/name,pathlib.Path('/opt')/node_unit_name(name),pathlib.Path('/var/lib')/name,pathlib.Path('/etc/systemd/system')/(name+'.service'),
                pathlib.Path('/etc/systemd/system')/(node_unit_name(name)+'.service')))
name=base
state_base=pathlib.Path('/var/lib')
candidates=[state_base/base,*sorted(state_base.glob(base+'-*'))]
for candidate in candidates:
    if candidate.name!=base and not re.fullmatch(re.escape(base)+r'-[a-f0-9]{16}',candidate.name):continue
    if candidate.is_symlink():raise RuntimeError('symlinked instance state')
    if matches(node_program(candidate.name)):
        name=candidate.name
        break
else:
    if occupied(base):
        # Pre-management installations can be upgraded in place only by their own node.
        legacy=pathlib.Path('/var/lib')/base/'config.json'
        same=False
        original=pathlib.Path('/opt')/base
        if (legacy.is_file() and original.is_dir() and not original.is_symlink()
                and (original/'agent').is_file() and not (original/'management.json').exists()):
            old=json.loads(legacy.read_bytes())
            same=(old.get('node_id'),old.get('controller_url'))==(config['node_id'],config['controller_url'])
        if not same:
            name=base+'-'+suffix
            if occupied(name):raise RuntimeError('instance path is already in use')
legacy_install=pathlib.Path('/opt')/name
install=pathlib.Path('/opt')/node_unit_name(name)
state=pathlib.Path('/var/lib')/name
unit=pathlib.Path('/etc/systemd/system')/(node_unit_name(name)+'.service')
sudo=pathlib.Path('/etc/sudoers.d')/('vistart-probe-recovery' if name==base else name+'-recovery')
identity=None
files={}
def capture(path):
    if path.is_symlink():raise RuntimeError('symbolic link rejected')
    if path.exists():
        st=path.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_size>32*1024*1024:raise RuntimeError('unsafe managed file')
        files[path]=(path.read_bytes(),st.st_uid,st.st_gid,stat.S_IMODE(st.st_mode))
    else:files[path]=None
def relabel(path):
    tool=shutil.which('restorecon')
    if tool:subprocess.run([tool,'-F',str(path)],check=True,stdout=subprocess.DEVNULL)
def atomic(path,raw,uid=0,gid=0,mode=0o600):
    fd,name=tempfile.mkstemp(prefix='.yuji-',dir=path.parent)
    try:
        os.fchown(fd,uid,gid);os.fchmod(fd,mode)
        with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(name,path)
        relabel(path)
    finally:
        if os.path.exists(name):os.unlink(name)
def service(action,check=True):
    return subprocess.run(['systemctl',action,unit.name],check=check,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
def keyfile(home,uid,gid):
    home=pathlib.Path(home);checkdir(home)
    directory=home/'.ssh';checkdir(directory)
    directory.mkdir(mode=0o700,exist_ok=True)
    os.chown(directory,uid,gid);directory.chmod(0o700)
    if directory.stat().st_uid not in (0,uid):raise RuntimeError('unsafe SSH directory owner')
    fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        source=os.open('authorized_keys',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)
    except FileNotFoundError:
        raw=b'';existed=False
    else:
        with os.fdopen(source,'rb') as f:
            st=os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_size>1024*1024:raise RuntimeError('unsafe SSH keys')
            raw=f.read();existed=True
    return dict(fd=fd,raw=raw,uid=uid,gid=gid,existed=existed,path=directory/'authorized_keys')
def putkeys(entry,raw):
    name='.yuji-'+os.urandom(16).hex()
    fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=entry['fd'])
    try:
        os.fchown(fd,entry['uid'],entry['gid'])
        with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
        os.rename(name,'authorized_keys',src_dir_fd=entry['fd'],dst_dir_fd=entry['fd'])
        os.fsync(entry['fd'])
        relabel(entry['path'])
    finally:
        try:os.unlink(name,dir_fd=entry['fd'])
        except FileNotFoundError:pass
managed=[install/'agent',install/'agent.manifest',install/'management.json',state/'config.json',unit,sudo]
identity_unit=unit.parent/(unit.name+'.d')/'95-direct-identity.conf'
menu=pathlib.Path('/usr/local/bin/wren-node')
menu.parent.mkdir(mode=0o755,parents=True,exist_ok=True)
checked_program_dir(menu.parent)
capture(menu)
if files[menu] and b'# YJmonitor managed node menu' not in files[menu][0].splitlines()[:3]:
    raise RuntimeError('wren-node command already exists and is not managed by YJmonitor')
old_menu=menu.with_name('YJnode')
if old_menu.is_file() and not old_menu.is_symlink():
    old_stat=old_menu.stat()
    if old_stat.st_uid==0 and not old_stat.st_mode&0o022 and old_stat.st_size<131072 and old_menu.read_bytes().startswith(b'#!/usr/bin/python3 -I\n# YJmonitor managed node menu\n'):
        capture(old_menu)
migrate_node(name)
account='vistart-probe' if name==base else 'yjagent-'+name[-16:]
created_account=False
try:agent=pwd.getpwnam(account)
except KeyError:
    subprocess.run(['useradd','--system','--user-group','--no-create-home','--home-dir',str(state),'--shell','/usr/sbin/nologin',account],check=True)
    agent=pwd.getpwnam(account)
    created_account=True
if name!=base and (agent.pw_dir!=str(state) or agent.pw_shell!='/usr/sbin/nologin' or agent.pw_uid==0):
    raise RuntimeError('service user already exists with another owner')
def checkdir(path):
    if path.exists() and (path.is_symlink() or not path.is_dir()):raise RuntimeError('unsafe installation directory')
    if path.resolve()!=path:raise RuntimeError('symlinked installation directory')
checkdir(install);checkdir(state)
created_install,created_state=not install.exists(),not state.exists()
install.mkdir(mode=0o755,exist_ok=True);os.chown(install,0,0);install.chmod(0o755)
state.mkdir(mode=0o700,exist_ok=True)
lock=open(install/'manage.lock','a')
fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
old_dir=(state.stat().st_uid,state.stat().st_gid,stat.S_IMODE(state.stat().st_mode))
created_link=not os.path.lexists(legacy_install)
if not created_link and not (legacy_install.is_symlink() and legacy_install.resolve()==install):
    raise RuntimeError('旧 Agent 路径属于其他实例')
for path in [*managed,install/'wren-agent',identity_unit]:capture(path)
oldmeta=json.loads(files[install/'management.json'][0]) if files[install/'management.json'] else None
keys={}
keys[user.pw_dir]=keyfile(user.pw_dir,user.pw_uid,user.pw_gid)
if oldmeta and oldmeta['ssh_home'] not in keys:
    keys[oldmeta['ssh_home']]=keyfile(oldmeta['ssh_home'],oldmeta['ssh_uid'],oldmeta['ssh_gid'])
was_active=service('is-active',False).returncode==0;was_enabled=service('is-enabled',False).returncode==0
try:
    if created_link:legacy_install.symlink_to(install.name, target_is_directory=True)
    os.chown(state,agent.pw_uid,agent.pw_gid);state.chmod(0o700)
    oldkeys=[oldmeta[k] for k in ('public_key','recovery_public')] if oldmeta else []
    incoming=pathlib.Path('authorized-key').read_text().strip()
    for home,entry in keys.items():
        lines=entry['raw'].decode().splitlines()
        lines=[line for line in lines if line!=incoming and not any(k in line for k in oldkeys)]
        if home==user.pw_dir:
            normal=incoming
            recovery=' '.join(pathlib.Path('recovery-public').read_text().split()[:2])
            command=f'{legacy_install}/agent --manage -config {state}/config.json'
            if user.pw_uid:
                subprocess.run(['sudo','-V'],check=True,stdout=subprocess.DEVNULL)
                atomic(sudo,(user.pw_name+' ALL=(root) NOPASSWD: '+command+'\n').encode(),mode=0o440)
                subprocess.run(['visudo','-cf',str(sudo)],check=True,stdout=subprocess.DEVNULL)
                command='/usr/bin/sudo -n '+command
            elif sudo.exists():sudo.unlink()
            lines += [normal,'restrict,command="'+command+'" '+recovery+' vistart-probe-recovery']
        putkeys(entry,('\n'.join(lines)+'\n').encode())
    enrollment=config.pop('certificateEnrollment',None)
    if enrollment:
        identity=issue_identity(enrollment,config['node_id'],agent.pw_gid)
        checkdir(identity_unit.parent)
        identity_unit.parent.mkdir(mode=0o755,exist_ok=True)
        atomic(identity_unit,('[Service]\nEnvironment=YJ_AGENT_MTLS_IDENTITY='+str(identity)+'\n').encode(),mode=0o644)
    normal='ssh-ed25519 '+pathlib.Path('authorized-key').read_text().split('ssh-ed25519 ',1)[1].split()[0]
    recovery=' '.join(pathlib.Path('recovery-public').read_text().split()[:2])
    meta={'node_id':config['node_id'],'ssh_home':user.pw_dir,'ssh_uid':user.pw_uid,'ssh_gid':user.pw_gid,'public_key':normal,'recovery_public':recovery}
    atomic(install/'agent',pathlib.Path('agent').read_bytes(),mode=0o755)
    atomic(install/'agent.manifest',pathlib.Path('agent.manifest').read_bytes())
    atomic(install/'management.json',json.dumps(meta).encode())
    atomic(state/'config.json',json.dumps(config).encode(),agent.pw_uid,agent.pw_gid)
    menu_bytes=pathlib.Path('wren-node').read_bytes()
    atomic(menu,menu_bytes,mode=0o755)
    if old_menu in files:atomic(old_menu,menu_bytes,mode=0o755)
    atomic(unit,f"""[Unit]
Description=Yuji Probe monitoring agent
After=network-online.target
Wants=network-online.target
[Service]
Type=exec
User={account}
Group={account}
{executable_lines(install/'agent', install/'wren-agent')} -config {state}/config.json
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths={state}
PrivateTmp=true
PrivateDevices=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
LockPersonality=true
CapabilityBoundingSet=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
UMask=0077
MemoryMax=96M
CPUQuota=10%
TasksMax=32
LimitNOFILE=128
[Install]
WantedBy=multi-user.target
Alias={name}.service
""".encode(),mode=0o644)
    subprocess.run(['systemctl','daemon-reload'],check=True)
    before=time.time();service('enable');service('restart')
    expected=hashlib.sha256(config['token'].encode()).hexdigest()
    for _ in range(50):
        try:health=json.loads((state/'agent.health').read_text())
        except (OSError,ValueError):health={}
        if health.get('at',0)>before and health.get('node_id')==config['node_id'] and health.get('controller_url')==config['controller_url'] and health.get('credential_digest')==expected:break
        time.sleep(1)
    else:raise RuntimeError('new Agent did not confirm WSS connection')
except BaseException:
    service('stop',False)
    if not was_enabled:service('disable',False)
    for path,value in files.items():
        if value is None:
            try:path.unlink()
            except FileNotFoundError:pass
        else:atomic(path,*value)
    for entry in keys.values():
        if entry['existed']:putkeys(entry,entry['raw'])
        else:
            try:os.unlink('authorized_keys',dir_fd=entry['fd'])
            except FileNotFoundError:pass
    os.chown(state,*old_dir[:2]);state.chmod(old_dir[2])
    subprocess.run(['systemctl','daemon-reload'],check=False)
    if was_enabled:service('enable',False)
    if was_active:service('start',False)
    if identity:
        for leaf in ('client.key','client.pem'):(identity/leaf).unlink(missing_ok=True)
        identity.rmdir()
    if created_link and legacy_install.is_symlink() and legacy_install.resolve()==install:legacy_install.unlink()
    if created_install:
        (install/'manage.lock').unlink(missing_ok=True)
        if not any(install.iterdir()):install.rmdir()
    if created_state and not any(state.iterdir()):state.rmdir()
    if created_account:subprocess.run(['userdel',account],check=False)
    raise
finally:
    for entry in keys.values():os.close(entry['fd'])
print('被控管理菜单：sudo wren-node')
print('probe_install_ok')
PY
