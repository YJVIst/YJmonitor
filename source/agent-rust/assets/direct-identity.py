# Runs on the Agent host. Key material stays local and is only readable by the service.
import hashlib, json, os, pathlib, pwd, ssl, subprocess, tempfile, urllib.parse, urllib.request
def issue_identity(enrollment, node, gid):
    origin=enrollment['origin']
    u=urllib.parse.urlsplit(origin)
    if u.scheme!='https' or not u.hostname or u.username or u.password or u.path or u.query or u.fragment:
        raise ValueError('invalid certificate issuer address')
    class SameEndpoint(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args):raise ValueError('certificate issuer redirected')
    root=pathlib.Path('/etc/vistart-probe-agent-identities')
    root.mkdir(mode=0o750,exist_ok=True)
    if root.is_symlink() or root.stat().st_uid!=0 or root.stat().st_mode&0o022:raise ValueError('unsafe identity directory')
    os.chown(root,0,0)
    root.chmod(0o711)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        folder=pathlib.Path(tmp)
        key=folder/'client.key'
        csr=subprocess.check_output(['openssl','req','-new','-newkey','ec','-pkeyopt','ec_paramgen_curve:P-256','-nodes','-keyout',str(key),'-subj','/CN='+node],stderr=subprocess.DEVNULL)
        body=json.dumps({'ticket':enrollment['ticket'],'csr':csr.decode('ascii')}).encode()
        req=urllib.request.Request(origin+'/api/enroll/certificate',data=body,headers={'Content-Type':'application/json'})
        tls=ssl.create_default_context()
        tls.minimum_version=tls.maximum_version=ssl.TLSVersion.TLSv1_3
        https=urllib.request.HTTPSHandler(context=tls)
        with urllib.request.build_opener(urllib.request.ProxyHandler({}),SameEndpoint(),https).open(req,timeout=20) as response:
            cert=json.loads(response.read(32769))['certificate'].encode('ascii')
        pub=subprocess.check_output(['openssl','x509','-pubkey','-noout'],input=cert)
        if pub!=subprocess.check_output(['openssl','pkey','-in',str(key),'-pubout']):raise ValueError('wrong certificate public key')
        pem=folder/'client.pem';pem.write_bytes(cert)
        for p in (key,pem):
            os.chown(p,0,gid);p.chmod(0o440)
        os.chown(folder,0,gid);folder.chmod(0o750)
        dest=root/hashlib.sha256(cert).hexdigest()
        os.rename(folder,dest)
        return dest
