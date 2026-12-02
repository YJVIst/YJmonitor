// The TLS terminator overwrites the attestation headers. Only the configured
// terminator has the credential that authenticates those headers to this service.
use crate::core::constant;
use axum::http::HeaderMap;
use rustls_pki_types::{CertificateDer, pem::PemObject};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    fs::File,
    io::Read,
    os::unix::fs::PermissionsExt,
    path::Path,
};
use zeroize::Zeroizing;

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum Ingress {
    Nginx,
    Cloudflare,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Policy {
    ingress: Ingress,
    proxy_secret: String,
    require_all: bool,
    nodes: HashMap<String, Vec<String>>,
}

fn hex256(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn single<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    let mut values = headers.get_all(name).iter();
    let value = values.next()?.to_str().ok()?;
    values.next().is_none().then_some(value)
}

impl Policy {
    pub fn configured() -> Result<Option<Self>, &'static str> {
        let Some(path) = std::env::var_os("YJ_AGENT_MTLS_POLICY") else {
            return Ok(None);
        };
        let path = Path::new(&path);
        if !path.is_absolute() {
            return Err("client certificate policy path must be absolute");
        }
        let f = File::open(path).map_err(|_| "client certificate policy unavailable")?;
        let meta = f
            .metadata()
            .map_err(|_| "client certificate policy unavailable")?;
        if !meta.is_file() || meta.permissions().mode() & 0o027 != 0 {
            return Err("invalid client certificate policy permissions");
        }
        let mut raw = Zeroizing::new(Vec::new());
        f.take(1024 * 1024 + 1)
            .read_to_end(&mut raw)
            .map_err(|_| "cannot read client certificate policy")?;
        if raw.len() > 1024 * 1024 {
            return Err("client certificate policy too large");
        }
        let policy: Self =
            serde_json::from_slice(&raw).map_err(|_| "invalid client certificate policy")?;
        policy.validate()?;
        Ok(Some(policy))
    }

    fn validate(&self) -> Result<(), &'static str> {
        let mut assigned = HashSet::new();
        if !hex256(&self.proxy_secret) || self.nodes.len() > crate::core::MAX_NODES {
            return Err("invalid client certificate policy");
        }
        for (node, pins) in &self.nodes {
            if !(8..=64).contains(&node.len())
                || !node
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
                || pins.len() > 2
                || pins.iter().any(|pin| !hex256(pin) || !assigned.insert(pin))
            {
                return Err("invalid or duplicate client certificate binding");
            }
        }
        Ok(())
    }

    fn fingerprint(&self, headers: &HeaderMap) -> Option<String> {
        if !constant(single(headers, "x-yj-cert-proxy")?, &self.proxy_secret)
            || single(headers, "x-yj-cert-verified") != Some("SUCCESS")
        {
            return None;
        }
        let identity = single(headers, "x-yj-cert-identity")?;
        if identity.len() > 16384 {
            return None;
        }
        match self.ingress {
            Ingress::Cloudflare => {
                let digest = identity.to_ascii_lowercase();
                hex256(&digest).then_some(digest)
            }
            Ingress::Nginx => {
                let pem = percent_encoding::percent_decode_str(identity).collect::<Vec<_>>();
                let cert = CertificateDer::from_pem_slice(&pem).ok()?;
                Some(hex::encode(Sha256::digest(cert.as_ref())))
            }
        }
    }
}

// Some(true) means both the verified leaf and its node binding matched.
// A revoked node remains present with an empty list, including during migration.
#[cfg(test)]
pub fn authorize(policy: Option<&Policy>, node: &str, headers: &HeaderMap) -> Option<bool> {
    authorize_issued(policy, node, headers, &[], false)
}
pub fn authorize_issued(
    policy: Option<&Policy>,
    node: &str,
    headers: &HeaderMap,
    issued: &[String],
    strict: bool,
) -> Option<bool> {
    if strict {
        let policy = policy?;
        let digest = policy.fingerprint(headers)?;
        let pins = policy.nodes.get(node).map(Vec::as_slice).unwrap_or(issued);
        return pins.contains(&digest).then_some(true);
    }
    let required = headers.contains_key("x-yj-require-mtls");
    let Some(policy) = policy else {
        return (!required).then_some(false);
    };
    if let Some(pins) = policy.nodes.get(node) {
        let cert = policy.fingerprint(headers)?;
        return pins.contains(&cert).then_some(true);
    }
    (!policy.require_all && !required && policy.fingerprint(headers).is_none()).then_some(false)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn policy() -> Policy {
        Policy {
            ingress: Ingress::Cloudflare,
            proxy_secret: "a".repeat(64),
            require_all: false,
            nodes: HashMap::from([("test-node".into(), vec!["b".repeat(64)])]),
        }
    }

    #[test]
    fn certificate_is_bound_to_one_node_and_requires_trusted_verification() {
        let mut p = policy();
        let mut h = HeaderMap::new();
        assert_eq!(authorize(Some(&p), "test-node", &h), None);
        assert_eq!(authorize(Some(&p), "old-node", &h), Some(false));
        h.insert("x-yj-cert-verified", "SUCCESS".parse().unwrap());
        h.insert("x-yj-cert-identity", "b".repeat(64).parse().unwrap());
        assert_eq!(authorize(Some(&p), "test-node", &h), None);
        h.insert("x-yj-cert-proxy", "a".repeat(64).parse().unwrap());
        assert_eq!(authorize(Some(&p), "test-node", &h), Some(true));
        assert_eq!(authorize(Some(&p), "old-node", &h), None);
        h.append("x-yj-cert-identity", "c".repeat(64).parse().unwrap());
        assert_eq!(authorize(Some(&p), "test-node", &h), None);
        h.insert("x-yj-cert-identity", "c".repeat(64).parse().unwrap());
        assert_eq!(authorize(Some(&p), "test-node", &h), None);
        p.nodes.get_mut("test-node").unwrap().push("c".repeat(64));
        assert_eq!(authorize(Some(&p), "test-node", &h), Some(true));
        p.nodes.get_mut("test-node").unwrap().clear();
        assert_eq!(authorize(Some(&p), "test-node", &h), None);
        p.require_all = true;
        assert_eq!(authorize(Some(&p), "old-node", &HeaderMap::new()), None);
    }

    #[test]
    fn enrolled_leaf_needs_verified_ingress_and_revocation_wins() {
        let mut p = policy();
        let leaf = "c".repeat(64);
        let pins = vec![leaf.clone()];
        let mut headers = HeaderMap::new();
        assert_eq!(
            authorize_issued(Some(&p), "new-node", &headers, &pins, true),
            None
        );
        headers.insert("x-yj-cert-proxy", "a".repeat(64).parse().unwrap());
        headers.insert("x-yj-cert-verified", "SUCCESS".parse().unwrap());
        headers.insert("x-yj-cert-identity", leaf.parse().unwrap());
        assert_eq!(
            authorize_issued(Some(&p), "new-node", &headers, &pins, true),
            Some(true)
        );
        assert_eq!(
            authorize_issued(Some(&p), "other-node", &headers, &[], true),
            None
        );
        p.nodes.insert("new-node".into(), vec![]);
        assert_eq!(
            authorize_issued(Some(&p), "new-node", &headers, &pins, true),
            None
        );
    }

    #[test]
    fn explicit_client_request_never_selects_legacy_mode() {
        let mut h = HeaderMap::new();
        h.insert("x-yj-require-mtls", "1".parse().unwrap());
        assert_eq!(authorize(None, "test-node", &h), None);
        assert_eq!(authorize(Some(&policy()), "old-node", &h), None);
    }

    #[test]
    fn certificate_cannot_be_assigned_to_two_nodes() {
        let mut p = policy();
        assert!(p.validate().is_ok());
        p.nodes.insert("other-node".into(), vec!["b".repeat(64)]);
        assert!(p.validate().is_err());
    }
}
