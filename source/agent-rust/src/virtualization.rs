use crate::{monitor::read_text, wire::valid_virtualization_id};
use std::{path::Path, process::Command};

#[cfg(target_arch = "x86_64")]
pub(super) fn kvm_steal_time() -> bool {
    kvm_steal_time_from_cpuid(|leaf| raw_cpuid::native_cpuid::cpuid_count(leaf, 0))
}

#[cfg(not(target_arch = "x86_64"))]
pub(super) fn kvm_steal_time() -> bool {
    false
}

#[cfg(target_arch = "x86_64")]
fn kvm_steal_time_from_cpuid(read: impl Fn(u32) -> raw_cpuid::CpuIdResult) -> bool {
    const HYPERVISOR_PRESENT: u32 = 1 << 31;
    const KVM_FEATURE_STEAL_TIME: u32 = 1 << 5;
    if read(1).ecx & HYPERVISOR_PRESENT == 0 {
        return false;
    }
    // KVM can share the CPUID range with another hypervisor interface.
    for base in (0x4000_0000..0x4001_0000).step_by(0x100) {
        let signature = read(base);
        if (signature.ebx, signature.ecx, signature.edx)
            == (
                u32::from_le_bytes(*b"KVMK"),
                u32::from_le_bytes(*b"VMKV"),
                u32::from_le_bytes(*b"M\0\0\0"),
            )
        {
            // Old KVM returns zero for its maximum leaf, implying base + 1.
            return (signature.eax == 0 || signature.eax > base)
                && read(base + 1).eax & KVM_FEATURE_STEAL_TIME != 0;
        }
    }
    false
}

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

    #[cfg(target_arch = "x86_64")]
    #[test]
    fn steal_capability_requires_the_kvm_feature_leaf() {
        use raw_cpuid::CpuIdResult;

        let query = |hypervisor, base, max, vendor, flags| {
            kvm_steal_time_from_cpuid(|leaf| {
                let mut r = CpuIdResult {
                    eax: 0,
                    ebx: 0,
                    ecx: 0,
                    edx: 0,
                };
                if leaf == 1 && hypervisor {
                    r.ecx = 1 << 31;
                } else if leaf == base {
                    (r.eax, r.ebx, r.ecx, r.edx) = (max, vendor, 0x564b4d56, 0x4d);
                } else if leaf == base + 1 {
                    r.eax = flags;
                }
                r
            })
        };
        let base = 0x4000_0000;
        let kvm = 0x4b4d564b;
        assert!(query(true, base, base + 1, kvm, 0x0100_007b));
        assert!(query(true, base + 0x100, base + 0x101, kvm, 1 << 5));
        assert!(query(true, base, 0, kvm, 1 << 5));
        assert!(!query(false, base, base + 1, kvm, 1 << 5));
        assert!(!query(true, base, base + 1, 0, 1 << 5));
        assert!(!query(true, base, base, kvm, 1 << 5));
        assert!(!query(true, base, base + 1, kvm, 1 << 4));
    }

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
