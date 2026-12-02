use crate::core::*;
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::{fs, path::PathBuf};

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Binding {
    pub main: String,
    pub agent: String,
}
pub(crate) fn hostname(value: &str) -> ApiResult<String> {
    let name = value.trim().to_ascii_lowercase();
    let labels: Vec<_> = name.split('.').collect();
    if name.len() > 253
        || labels.len() < 2
        || !labels
            .last()
            .unwrap()
            .starts_with(|c: char| c.is_ascii_alphabetic())
        || labels.iter().any(|l| {
            l.is_empty()
                || l.len() > 63
                || l.starts_with('-')
                || l.ends_with('-')
                || !l.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
        })
    {
        return Err(ApiError::new(
            400,
            "请填写完整域名，不含协议、端口或路径；国际化域名可使用 Punycode",
        ));
    }
    Ok(name)
}
impl Binding {
    pub fn validate(&self) -> ApiResult<Self> {
        let main = hostname(&self.main)?;
        let agent = hostname(&self.agent)?;
        if main == agent {
            return Err(ApiError::new(400, "站点主域名与 Agent 副域名需要不同"));
        }
        Ok(Self { main, agent })
    }
}
impl App {
    pub fn agent_origin(&self) -> String {
        self.0
            .agent_domain
            .as_ref()
            .map(|d| format!("https://{d}"))
            .unwrap_or_else(|| self.0.origin.clone())
    }
}
pub fn configured(origin: &str) -> Result<Option<String>, &'static str> {
    let Ok(raw) = std::env::var("YJ_AGENT_DOMAIN") else {
        return Ok(None);
    };
    let main = origin
        .strip_prefix("https://")
        .ok_or("dual domains require HTTPS")?;
    let b = Binding {
        main: main.into(),
        agent: raw,
    }
    .validate()
    .map_err(|_| "invalid domain bindings")?;
    Ok(Some(b.agent))
}
pub fn api(app: &App, i: &mut Inner, c: &Context, body: &[u8]) -> ApiResult<ApiReply> {
    let _session = app.guard(i, c, true, c.method != "GET")?;
    let queue = std::env::var_os("YJ_DOMAIN_QUEUE").map(PathBuf::from);
    if c.method == "GET" {
        let status = queue
            .as_ref()
            .and_then(|q| read_json::<serde_json::Value>(&q.join("result.json")).ok());
        return Ok(ApiReply::ok(
            json!({"main":app.0.origin.strip_prefix("https://").unwrap_or(""),"agent":app.0.agent_domain,"available":queue.as_ref().is_some_and(|q|q.is_dir()),"pending":queue.as_ref().is_some_and(|q|q.join("request.json").exists()),"result":status}),
        ));
    }
    if c.method != "PUT" {
        return Err(ApiError::new(405, "请求方法不正确"));
    }
    crate::auth::require_elevated(i, c)?;
    let b = decode::<Binding>(body)?.validate()?;
    let q = queue
        .filter(|q| q.is_absolute() && q.is_dir())
        .ok_or_else(|| ApiError::new(409, "请先在主控机启用域名绑定服务"))?;
    // Link a complete request into the queue without replacing an in-flight job.
    let tmp = q.join(format!(".binding-{}", token()));
    atomic_json(&tmp, &b).map_err(|_| ApiError::new(503, "域名绑定队列不可写"))?;
    let res = fs::hard_link(&tmp, q.join("request.json"));
    let _ = fs::remove_file(tmp);
    res.map_err(|e| {
        if e.kind() == std::io::ErrorKind::AlreadyExists {
            ApiError::new(409, "已有域名绑定正在执行")
        } else {
            ApiError::new(503, "无法提交域名绑定")
        }
    })?;
    app.record(i, "domains_requested", &format!("{} / {}", b.main, b.agent));
    Ok(ApiReply::ok(json!({"pending":true})))
}

pub fn install_config(app: &App, node: &str, mut config: serde_json::Value) -> serde_json::Value {
    config["panel_origin"] = json!(app.0.origin);
    if app.0.agent_domain.is_some() {
        let ticket = token();
        let mut i = app.lock();
        i.certificate_tickets
            .retain(|_, (id, expires)| id != node && *expires >= now());
        i.certificate_tickets
            .insert(ticket.clone(), (node.to_owned(), now() + 600));
        config["certificateEnrollment"] = json!({"origin":app.agent_origin(),"ticket":ticket});
    }
    config
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CertificateRequest {
    ticket: String,
    csr: String,
}

pub async fn issue_certificate(app: App, body: Vec<u8>) -> ApiResult<ApiReply> {
    use rustls_pki_types::{CertificateDer, pem::PemObject};
    use sha2::{Digest, Sha256};
    use std::process::Stdio;
    use tokio::io::AsyncWriteExt;
    let r: CertificateRequest = decode(&body)?;
    if app.0.agent_domain.is_none()
        || r.ticket.len() != 64
        || r.csr.len() > 8192
        || !r.csr.starts_with("-----BEGIN CERTIFICATE REQUEST-----")
    {
        return Err(ApiError::new(400, "证书请求无效"));
    }
    let (node, expires) = app
        .lock()
        .certificate_tickets
        .remove(&r.ticket)
        .filter(|(_, e)| *e >= now())
        .ok_or_else(|| ApiError::new(401, "证书接入授权已过期或已使用"))?;
    let cred =
        PathBuf::from(std::env::var_os("CREDENTIALS_DIRECTORY").ok_or_else(ApiError::internal)?);
    let mut child = tokio::process::Command::new("openssl")
        .args([
            "x509",
            "-req",
            "-sha256",
            "-days",
            "365",
            "-set_serial",
            &format!("0x{}", &token()[..32]),
            "-CA",
        ])
        .arg(cred.join("direct-ca.pem"))
        .arg("-CAkey")
        .arg(cred.join("direct-ca.key"))
        .arg("-extfile")
        .arg(cred.join("direct-leaf.cnf"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .map_err(|_| ApiError::internal())?;
    child
        .stdin
        .take()
        .ok_or_else(ApiError::internal)?
        .write_all(r.csr.as_bytes())
        .await
        .map_err(|_| ApiError::internal())?;
    let output = tokio::time::timeout(std::time::Duration::from_secs(8), child.wait_with_output())
        .await
        .map_err(|_| ApiError::internal())?
        .map_err(|_| ApiError::internal())?;
    if !output.status.success() {
        return Err(ApiError::new(400, "客户端 CSR 签名校验失败"));
    }
    let der = CertificateDer::from_pem_slice(&output.stdout).map_err(|_| ApiError::internal())?;
    let pin = hex::encode(Sha256::digest(der.as_ref()));
    let mut i = app.lock();
    let mut data = i.data.clone();
    if now() > expires
        || !data
            .nodes
            .iter()
            .any(|n| n.public.id == node && !n.removing)
    {
        return Err(ApiError::new(409, "节点已移除或接入超时"));
    }
    let pins = &mut data
        .secrets
        .get_mut(&node)
        .ok_or_else(ApiError::internal)?
        .client_pins;
    pins.push(pin);
    if pins.len() > 2 {
        pins.drain(..pins.len() - 2);
    }
    app.save_data(&mut i, data)?;
    app.record(&mut i, "agent_certificate_issued", &node);
    Ok(ApiReply::ok(
        json!({"certificate":std::str::from_utf8(&output.stdout).map_err(|_|ApiError::internal())?}),
    ))
}
