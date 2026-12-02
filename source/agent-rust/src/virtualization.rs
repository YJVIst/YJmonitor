use crate::{monitor::read_text, wire::valid_virtualization_id};
use std::{path::Path, process::Command};

fn systemd_result(code: Option<i32>, stdout: &[u8]) -> Option<&str> {
    let id = std::str::from_utf8(stdout).ok()?.trim();
    match (code, id) {
        (Some(1), "none") => Some("physical"),
        (Some(0), id) if valid_virtualization_id(id) && !matches!(id, "none" | "physical") => {
            Some(id)
        }
        _ => None,
    }
}

pub(super) fn detect() -> String {
    if let Some(id) = Command::new("/usr/bin/systemd-detect-virt")
        .output()
        .ok()
        .and_then(|result| systemd_result(result.status.code(), &result.stdout).map(str::to_owned))
    {
        return id;
    }

    // Minimal distributions may lack systemd. Only use positive guest evidence here.
    for (marker, id) in [("/run/.containerenv", "podman"), ("/.dockerenv", "docker")] {
        if Path::new(marker).exists() {
            return id.into();
        }
    }
    let container = read_text("/run/systemd/container", 64).unwrap_or_default();
    let id = container.trim();
    if valid_virtualization_id(id) && !matches!(id, "none" | "physical") {
        return id.into();
    }
    let vendor = read_text("/sys/class/dmi/id/sys_vendor", 256).unwrap_or_default();
    let product = read_text("/sys/class/dmi/id/product_name", 256).unwrap_or_default();
    let cpu = read_text("/proc/cpuinfo", 8 * 1024 * 1024).unwrap_or_default();
    guest_from_hardware(vendor.trim(), product.trim(), &cpu).into()
}

fn guest_from_hardware(vendor: &str, product: &str, cpu: &str) -> &'static str {
    match (vendor, product) {
        ("VMware, Inc.", _) => "vmware",
        (_, "VirtualBox") => "oracle",
        ("Microsoft Corporation", "Virtual Machine") => "microsoft",
        ("Xen", _) => "xen",
        ("KVM", _) | (_, "KVM") => "kvm",
        ("QEMU", _) => "qemu",
        _ if cpu
            .lines()
            .filter_map(|line| line.split_once(':'))
            .any(|(key, flags)| {
                key.trim() == "flags" && flags.split_whitespace().any(|flag| flag == "hypervisor")
            }) =>
        {
            "vm-other"
        }
        _ => "unknown",
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn distinguishes_physical_from_failed_detection() {
        assert_eq!(systemd_result(Some(1), b"none\n"), Some("physical"));
        for invalid in [b"".as_slice(), b"none", b"physical", b"two words"] {
            assert_eq!(systemd_result(Some(0), invalid), None);
        }
        assert_eq!(systemd_result(Some(1), b""), None);
        assert_eq!(systemd_result(None, b"none"), None);
        for id in ["kvm", "docker", "lxc", "vm-other"] {
            assert_eq!(systemd_result(Some(0), id.as_bytes()), Some(id));
        }
    }

    #[test]
    fn fallback_requires_evidence_of_a_guest() {
        assert_eq!(guest_from_hardware("", "", "flags : vmx svm"), "unknown");
        assert_eq!(
            guest_from_hardware("", "", "flags : fpu hypervisor"),
            "vm-other"
        );
        assert_eq!(
            guest_from_hardware("Microsoft Corporation", "Surface", ""),
            "unknown"
        );
        assert_eq!(guest_from_hardware("VMware, Inc.", "", ""), "vmware");
    }
}
