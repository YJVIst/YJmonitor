"""Fixed, root-owned domain provisioning paths for the native YJ installer."""
import json
import os
import pathlib
import pwd
import secrets
import stat
import subprocess
import tempfile

import nginx_setup as nx


def domains(main, agent):
    main, agent = nx.domain_name(main), nx.domain_name(agent)
    if main == agent:
        raise ValueError('站点主域名和 Agent 副域名不能相同')
    return main, agent


def direct_dir():
    return nx.CONF.parent / 'direct-mtls'


def prepare_ca():
    dest = direct_dir()
    if dest.exists():
        nx.trusted(dest, directory=True)
        for name in ('ca.pem', 'ca.key', 'policy.json', 'headers.conf', 'leaf.cnf'):
            nx.trusted(dest / name)
        return
    with tempfile.TemporaryDirectory(dir=nx.CONF.parent) as tmp:
        stage = pathlib.Path(tmp) / 'ca'
        stage.mkdir(mode=0o700)
        nx.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                '-nodes', '-days', '3650', '-sha256', '-subj', '/CN=wren Agent Client CA',
                '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0', '-addext',
                'keyUsage=critical,keyCertSign,cRLSign', '-keyout', stage/'ca.key', '-out', stage/'ca.pem'],
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (stage/'ca.key').chmod(0o600)
        tool = pathlib.Path(__file__).with_name('agent-mtls.py')
        for args in (['init','nginx'], ['require-all'], ['nginx-headers',stage/'headers.conf']):
            nx.run(['python3',tool,stage/'policy.json',*args])
        nx.write(stage/'leaf.cnf','basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\n')
        proof=secrets.token_hex(32)
        nx.write(stage/'proof',proof)
        nx.write(stage/'proof.conf',f'location = /.well-known/yj-domain-binding {{ default_type text/plain; return 200 "{proof}"; }}\n')
        nx.write(stage/'agent-proof.conf',f'location = /.well-known/yj-domain-binding {{ if ($ssl_client_verify != SUCCESS) {{ return 403; }} default_type text/plain; return 200 "{proof}"; }}\n')
        nx.run(['openssl','req','-new','-newkey','ec','-pkeyopt','ec_paramgen_curve:P-256','-nodes','-subj','/CN=wren-ingress-test','-keyout',stage/'probe.key','-out',stage/'probe.csr'],stderr=subprocess.DEVNULL)
        nx.run(['openssl','x509','-req','-in',stage/'probe.csr','-CA',stage/'ca.pem','-CAkey',stage/'ca.key','-set_serial','1','-days','3650','-extfile',stage/'leaf.cnf','-out',stage/'probe.pem'],stderr=subprocess.DEVNULL)
        (stage/'probe.csr').unlink()
        stage.rename(dest)


def controller_config(tx, agent):
    dest=direct_dir()
    directory=nx.SYSTEMD / (nx.PANEL_SERVICE+'.service.d')
    nx.directory(directory,0o755)
    unit='[Service]\nEnvironment=YJ_AGENT_DOMAIN='+nx.domain_name(agent)+'\n'
    for name, source in [('direct-policy.json','policy.json'),('direct-ca.key','ca.key'),
                         ('direct-ca.pem','ca.pem'),('direct-leaf.cnf','leaf.cnf')]:
        unit+=f'LoadCredential={name}:{dest/source}\n'
    unit+='Environment=YJ_AGENT_MTLS_POLICY=%d/direct-policy.json\n'
    tx.put(directory/'95-direct-domains.conf',unit,0o644)


def agent_server(domain, port, ipv6, *, managed=True):
    domain=nx.domain_name(domain)
    if type(port) is not int or not 1024 <= port <= 65535:raise ValueError('服务端口无效')
    ca=direct_dir()
    settings=f'''    ssl_client_certificate {ca}/ca.pem;
    ssl_verify_client optional;
    ssl_verify_depth 2;
    include {ca}/agent-proof.conf;
    if ($host != {domain}) {{ return 421; }}
    if ($ssl_server_name != {domain}) {{ return 421; }}
    location = /api/agent {{
        if ($ssl_client_verify != SUCCESS) {{ return 403; }}
        include {ca}/headers.conf;
        proxy_pass http://127.0.0.1:{port};
        proxy_http_version 1.1;
        proxy_set_header Host {domain};
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header X-Real-IP $remote_addr;
        proxy_read_timeout 185s;
        proxy_buffering off;
    }}
    location / {{ return 404; }}
'''
    bootstrap=''
    for endpoint in ('script','claim','certificate'):
        bootstrap+=f'''    location = /api/enroll/{endpoint} {{
        proxy_pass http://127.0.0.1:{port};
        proxy_set_header Host {domain};
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Probe-Gateway "";
        proxy_read_timeout 185s;
        proxy_buffering off;
    }}
'''
    settings+=bootstrap
    if not managed:return settings
    cert,key=nx.cert_paths(domain)
    listen='    listen [::]:443 ssl;\n' if ipv6 else ''
    return nx.render(domain,port,False,ipv6)+f'''server {{
    listen 443 ssl;
{listen}    server_name {domain};
    ssl_certificate {cert};
    ssl_certificate_key {key};
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_tickets off;
    access_log off;
{settings}}}
'''


def queue_dir():
    # The service cannot rename the directory under its root-owned parent.
    return pathlib.Path('/var/lib')/(nx.NAME+'-domain-requests')


def enable(user=None, worker=None):
    queue=queue_dir()
    account=pwd.getpwnam(user or nx.NAME)
    if not queue.exists():
        queue.mkdir(mode=0o700)
        os.chown(queue,account.pw_uid,account.pw_gid)
    info=queue.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=account.pw_uid or info.st_mode&0o077:
        raise ValueError('域名绑定目录权限不正确')
    unit=nx.NAME+'-domains'
    directory=nx.SYSTEMD/(nx.PANEL_SERVICE+'.service.d')
    nx.directory(directory,0o755)
    nx.write(directory/'40-domain-queue.conf',f'[Service]\nEnvironment=YJ_DOMAIN_QUEUE={queue}\nReadWritePaths={queue}\n',0o644)
    nx.write(nx.SYSTEMD/(unit+'.path'),f'[Unit]\nDescription=wren domain binding requests\n[Path]\nPathExists={queue}/request.json\n[Install]\nWantedBy=multi-user.target\n',0o644)
    worker = worker or f'/usr/bin/python3 {nx.ROOT}/ops/manage.py apply-domains'
    nx.write(nx.SYSTEMD/(unit+'.service'),f'[Unit]\nDescription=Apply wren domain binding\n[Service]\nType=oneshot\nExecStart={worker}\nTimeoutStartSec=1200\nUMask=0077\n',0o644)
    nx.run(['systemctl','daemon-reload'])
    nx.run(['systemctl','enable','--now',unit+'.path'],stdout=subprocess.DEVNULL)


def apply_request(settings, configure, state, user=None):
    queue=queue_dir()
    name=queue/'request.json'
    result={'ok':False}
    try:
        fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as src:
            info=os.fstat(src.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=pwd.getpwnam(user or nx.NAME).pw_uid or info.st_size>2048:
                raise ValueError('域名绑定请求无效')
            req=json.loads(src.read(2049))
        main,agent=domains(req['main'],req['agent'])
        if not user and (nx.CONF/'site.json').exists():
            nx.setup(settings,configure,state,(main,agent))
        else:
            manual(settings,configure,main,agent)
        result={'ok':True,'message':'绑定已生效：'+main+' / '+agent}
    except Exception as error:
        result['message']='绑定失败：'+str(error)[:300]
    finally:
        # The queue is service-owned. Create and rename a new file; never open an
        # existing result for writing or follow links supplied by the service.
        fd,tmp=tempfile.mkstemp(dir=queue)
        try:
            with os.fdopen(fd,'w') as out:
                os.fchmod(out.fileno(),0o644)
                json.dump(result,out,ensure_ascii=False)
            os.replace(tmp,queue/'result.json')
        finally:pathlib.Path(tmp).unlink(missing_ok=True)
        name.unlink(missing_ok=True)


def manual(settings,configure,main,agent):
    prepare_ca()
    nx.verify_direct_dns(agent)
    # Check both externally managed TLS sites before changing the origin. The
    # secondary must recognize our CA; a TLS-terminating CDN cannot pass this probe.
    nx.verify_pair(main,agent,settings['port'],manual=True)
    tx=nx.Transaction()
    try:
        controller_config(tx,agent)
        configure('https://'+main,settings['port'])
    except BaseException:
        tx.rollback()
        configure(settings['origin'],settings['port'])
        raise


def disable():
    unit=nx.NAME+'-domains'
    if (nx.SYSTEMD/(unit+'.path')).exists():
        nx.run(['systemctl','disable','--now',unit+'.path'])
    for path in [nx.SYSTEMD/(unit+'.path'),nx.SYSTEMD/(unit+'.service'),
                 nx.SYSTEMD/(nx.PANEL_SERVICE+'.service.d')/'40-domain-queue.conf',
                 nx.SYSTEMD/(nx.PANEL_SERVICE+'.service.d')/'95-direct-domains.conf']:
        path.unlink(missing_ok=True)
