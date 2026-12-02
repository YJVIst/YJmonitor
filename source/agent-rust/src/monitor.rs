use crate::{
    Result, VERSION,
    wire::{MAX_CPUS, Metrics, NetworkInterface, Volume},
};
use std::{
    collections::{HashMap, HashSet},
    fs::{self, File},
    io::Read,
    os::unix::fs::MetadataExt,
    path::Path,
    time::Instant,
};

pub fn read_text(path: impl AsRef<Path>, limit: u64) -> Result<String> {
    let mut out = String::new();
    File::open(path)
        .map_err(|_| "metric unavailable")?
        .take(limit + 1)
        .read_to_string(&mut out)
        .map_err(|_| "metric unavailable")?;
    if out.len() as u64 > limit {
        return Err("metric too large");
    }
    Ok(out)
}
fn net_text(path: impl AsRef<Path>) -> String {
    read_text(path, 1024 * 1024)
        .unwrap_or_default()
        .trim()
        .into()
}
#[derive(Clone, Copy, Default, Debug)]
struct Cpu {
    total: u64,
    idle: u64,
    steal: Option<u64>,
}
fn cpu_ticks(fields: std::str::SplitWhitespace<'_>) -> Result<Cpu> {
    let mut sample = Cpu::default();
    let mut count = 0;
    for (i, field) in fields.take(8).enumerate() {
        let value = field.parse::<u64>().map_err(|_| "cpu invalid")?;
        sample.total = sample.total.checked_add(value).ok_or("cpu overflow")?;
        if i == 7 {
            sample.steal = Some(value);
        }
        if i == 3 || i == 4 {
            sample.idle = sample.idle.checked_add(value).ok_or("cpu overflow")?;
        }
        count += 1;
    }
    if count < 4 {
        return Err("cpu unavailable");
    }
    Ok(sample)
}

struct CpuSnapshot {
    total: Cpu,
    cores: Vec<Option<Cpu>>,
}

impl CpuSnapshot {
    fn parse(raw: &str) -> Result<Self> {
        let mut lines = raw.lines();
        let mut summary = lines.next().unwrap_or_default().split_whitespace();
        if summary.next() != Some("cpu") {
            return Err("cpu unavailable");
        }
        let total = cpu_ticks(summary)?;
        let mut cores = Vec::new();
        for line in lines.take_while(|line| line.starts_with("cpu")) {
            let mut fields = line.split_whitespace();
            let id = fields
                .next()
                .and_then(|name| name.strip_prefix("cpu"))
                .and_then(|id| id.parse::<usize>().ok())
                .filter(|id| *id < MAX_CPUS);
            if let Some(id) = id {
                if cores.len() <= id {
                    cores.resize(id + 1, None);
                }
                cores[id] = cpu_ticks(fields).ok();
            }
        }
        Ok(Self { total, cores })
    }

    fn core_usage(
        &self,
        previous: Option<&Self>,
        vm: bool,
        kvm_steal_time: bool,
    ) -> Vec<Option<f64>> {
        self.cores
            .iter()
            .enumerate()
            .map(|(id, &now)| {
                let old = *previous?.cores.get(id)?;
                cpu_interval(old, now?, vm, kvm_steal_time).0
            })
            .collect()
    }
}

#[cfg(test)]
fn parse_cpu(raw: &str) -> Result<Cpu> {
    CpuSnapshot::parse(raw).map(|s| s.total)
}
fn cpu_interval(
    previous: Option<Cpu>,
    now: Cpu,
    vm: bool,
    kvm_steal_time: bool,
) -> (Option<f64>, Option<f64>) {
    let Some(old) = previous else {
        return (None, None);
    };
    let Some(total) = now.total.checked_sub(old.total).filter(|v| *v > 0) else {
        return (None, None);
    };
    let Some(busy) = now
        .idle
        .checked_sub(old.idle)
        .and_then(|idle| total.checked_sub(idle))
    else {
        return (None, None);
    };
    // A zero boot counter is usable when KVM explicitly advertises steal accounting.
    let steal = now
        .steal
        .filter(|v| vm && (kvm_steal_time || *v > 0))
        .and_then(|v| v.checked_sub(old.steal?))
        .filter(|delta| *delta <= busy);
    let pct = |ticks: u64| (1000.0 * ticks as f64 / total as f64).round() / 10.0;
    (Some(pct(busy - steal.unwrap_or(0))), steal.map(pct))
}
fn memory(raw: &str) -> Result<(u64, u64, u64, u64)> {
    let mut values = HashMap::new();
    for line in raw.lines() {
        let mut f = line.split_whitespace();
        if let (Some(k), Some(v)) = (f.next(), f.next()) {
            if let Some(n) = v.parse::<u64>().ok().and_then(|x| x.checked_mul(1024)) {
                values.insert(k.trim_end_matches(':'), n);
            }
        }
    }
    let get = |k: &str| values.get(k).copied().unwrap_or(0);
    let total = get("MemTotal");
    if total == 0 {
        return Err("memory unavailable");
    }
    let available = values
        .get("MemAvailable")
        .copied()
        .unwrap_or_else(|| {
            get("MemFree")
                .saturating_add(get("Buffers"))
                .saturating_add(get("Cached"))
        })
        .min(total);
    let swap = get("SwapTotal");
    Ok((
        total,
        total - available,
        swap,
        swap - get("SwapFree").min(swap),
    ))
}
fn volumes() -> Vec<Volume> {
    let mut mounts = vec!["/".to_string()];
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for line in read_text("/proc/mounts", 4 * 1024 * 1024)
        .unwrap_or_default()
        .lines()
    {
        let f: Vec<_> = line.split_whitespace().collect();
        if f.len() < 3 || !["ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "vfat"].contains(&f[2]) {
            continue;
        }
        let p = f[1]
            .replace("\\040", " ")
            .replace("\\011", "\t")
            .replace("\\134", "\\");
        if p != "/" {
            mounts.push(p);
        }
    }
    for mount in mounts {
        if out.len() >= 16 {
            break;
        }
        let Ok(info) = fs::metadata(&mount) else {
            continue;
        };
        if seen.contains(&info.dev()) {
            continue;
        }
        let Ok(s) = rustix::fs::statfs(mount.as_str()) else {
            continue;
        };
        let Ok(size) = u64::try_from(s.f_bsize) else {
            continue;
        };
        if s.f_blocks == 0 || size == 0 {
            continue;
        }
        let Some(total) = s.f_blocks.checked_mul(size) else {
            continue;
        };
        let free = s.f_bfree.saturating_mul(size).min(total);
        seen.insert(info.dev());
        out.push(Volume {
            name: if out.is_empty() {
                "系统盘".into()
            } else {
                format!("数据盘 {}", out.len())
            },
            total,
            used: total - free,
        });
    }
    out
}
#[derive(Clone, Debug)]
struct Counters {
    rx: u64,
    tx: u64,
    index: String,
}
struct NetSample {
    counts: Counters,
    at: Instant,
}
fn valid_interface(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 15
        && name != "."
        && name != ".."
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.:@-".contains(&b))
}
fn parse_network(raw: &str) -> HashMap<String, Counters> {
    let mut result = HashMap::new();
    for line in raw.lines() {
        let Some((name, rest)) = line.rsplit_once(':') else {
            continue;
        };
        let name = name.trim();
        if name == "lo" || !valid_interface(name) {
            continue;
        }
        let f: Vec<_> = rest.split_whitespace().collect();
        if f.len() != 16 {
            continue;
        }
        if let (Ok(rx), Ok(tx)) = (f[0].parse::<u64>(), f[8].parse::<u64>()) {
            result.insert(
                name.into(),
                Counters {
                    rx,
                    tx,
                    index: String::new(),
                },
            );
        }
    }
    result
}
fn default_interfaces(v4: &str, v6: &str) -> HashSet<String> {
    let mut result = HashSet::new();
    let mut best = u64::MAX;
    let mut selected = "";
    for line in v4.lines() {
        let f: Vec<_> = line.split_whitespace().collect();
        if f.len() < 8 || f[1] != "00000000" || f[7] != "00000000" || f[0] == "lo" {
            continue;
        }
        if let (Ok(flags), Ok(metric)) = (u64::from_str_radix(f[3], 16), f[6].parse::<u64>()) {
            if flags & 1 != 0 && flags & 0x200 == 0 && metric < best {
                best = metric;
                selected = f[0];
            }
        }
    }
    if !selected.is_empty() {
        result.insert(selected.into());
    }
    best = u64::MAX;
    selected = "";
    for line in v6.lines() {
        let f: Vec<_> = line.split_whitespace().collect();
        if f.len() != 10
            || f[0] != "00000000000000000000000000000000"
            || f[1] != "00"
            || f[9] == "lo"
        {
            continue;
        }
        if let (Ok(flags), Ok(metric)) =
            (u64::from_str_radix(f[8], 16), u64::from_str_radix(f[5], 16))
        {
            if flags & 1 != 0 && flags & 0x200 == 0 && metric < best {
                best = metric;
                selected = f[9];
            }
        }
    }
    if !selected.is_empty() {
        result.insert(selected.into());
    }
    result
}
fn rate(now: u64, old: u64, seconds: f64, same: bool) -> Option<f64> {
    if !same || seconds <= 0.0 || now < old {
        return None;
    }
    let value = (now - old) as f64 / seconds;
    if !value.is_finite() || value > 1e14 {
        None
    } else {
        Some(value)
    }
}
pub struct Collector {
    previous: Option<CpuSnapshot>,
    network_previous: HashMap<String, NetSample>,
    model: String,
    virtualization: Option<String>,
    kvm_steal_time: bool,
    system: String,
}
impl Default for Collector {
    fn default() -> Self {
        Self::new()
    }
}
impl Collector {
    pub fn new() -> Self {
        let stat = read_text("/proc/stat", 4 * 1024 * 1024).unwrap_or_default();
        let mut model = format!("{} CPU", architecture());
        for line in read_text("/proc/cpuinfo", 8 * 1024 * 1024)
            .unwrap_or_default()
            .lines()
        {
            if let Some((k, v)) = line.split_once(':') {
                if k.trim() == "model name" {
                    model = v.trim().into();
                    break;
                }
            }
        }
        let release = read_text("/etc/os-release", 65536)
            .or_else(|_| read_text("/usr/lib/os-release", 65536))
            .unwrap_or_default();
        let system = os_name(&release);
        Self {
            previous: CpuSnapshot::parse(&stat).ok(),
            network_previous: HashMap::new(),
            model,
            virtualization: None,
            kvm_steal_time: crate::virtualization::kvm_steal_time(),
            system,
        }
    }
    fn network(&mut self, now: Instant) -> (Vec<NetworkInterface>, bool) {
        let Ok(raw) = read_text("/proc/net/dev", 4 * 1024 * 1024) else {
            self.network_previous.clear();
            return (vec![], false);
        };
        let defaults = default_interfaces(
            &net_text("/proc/net/route"),
            &net_text("/proc/net/ipv6_route"),
        );
        let mut out = Vec::new();
        let mut next = HashMap::new();
        for (name, mut value) in parse_network(&raw) {
            let root = Path::new("/sys/class/net").join(&name);
            value.index = net_text(root.join("ifindex"));
            let mut state = net_text(root.join("operstate"));
            if ![
                "up",
                "down",
                "unknown",
                "dormant",
                "lowerlayerdown",
                "notpresent",
                "testing",
            ]
            .contains(&state.as_str())
            {
                state = "unknown".into();
            }
            let old = self.network_previous.get(&name);
            let same =
                old.is_some_and(|p| p.counts.index == value.index && !value.index.is_empty());
            let seconds = old
                .map(|p| now.duration_since(p.at).as_secs_f64())
                .unwrap_or(0.0);
            out.push(NetworkInterface {
                name: name.clone(),
                state,
                default: defaults.contains(&name),
                r#virtual: fs::metadata(Path::new("/sys/devices/virtual/net").join(&name)).is_ok(),
                rx_bytes: value.rx,
                tx_bytes: value.tx,
                rx_rate: old.and_then(|p| rate(value.rx, p.counts.rx, seconds, same)),
                tx_rate: old.and_then(|p| rate(value.tx, p.counts.tx, seconds, same)),
            });
            next.insert(
                name,
                NetSample {
                    counts: value,
                    at: now,
                },
            );
        }
        self.network_previous = next;
        out.sort_by(|a, b| {
            b.default
                .cmp(&a.default)
                .then(a.r#virtual.cmp(&b.r#virtual))
                .then(a.name.cmp(&b.name))
        });
        out.truncate(64);
        (out, true)
    }
    pub fn sample(&mut self, country: &crate::country::Country) -> Result<Metrics> {
        let previous = self.previous.take();
        let now = CpuSnapshot::parse(&read_text("/proc/stat", 4 * 1024 * 1024)?)?;
        let (memory_total, memory_used, swap_total, swap_used) =
            memory(&read_text("/proc/meminfo", 1024 * 1024)?)?;
        let uptime = net_text("/proc/uptime")
            .split_whitespace()
            .next()
            .and_then(|v| v.parse::<f64>().ok())
            .filter(|v| v.is_finite() && *v >= 0.0)
            .unwrap_or(0.0) as u64;
        let (network, network_available) = self.network(Instant::now());
        let virtualization = self
            .virtualization
            .get_or_insert_with(crate::virtualization::detect);
        let vm = crate::wire::is_vm(virtualization);
        let (usage, cpu_steal) = cpu_interval(
            previous.as_ref().map(|p| p.total),
            now.total,
            vm,
            self.kvm_steal_time,
        );
        let cpu_cores = now.core_usage(previous.as_ref(), vm, self.kvm_steal_time);
        let cores = now.cores.iter().flatten().count().max(1);
        self.previous = Some(now);
        let cpu_temperature_c = if virtualization == "physical" {
            crate::temperature::read_cpu_temperature(
                Path::new("/sys/class/hwmon"),
                Path::new("/sys/class/thermal"),
            )
        } else {
            None
        };
        Ok(Metrics {
            boot_id: std::fs::read_to_string("/proc/sys/kernel/random/boot_id")
                .unwrap_or_default()
                .trim()
                .to_string(),
            network_available,
            network,
            latency_probe: true,
            cpu: usage.unwrap_or(0.0),
            cpu_cores,
            cpu_steal,
            cpu_model: self.model.clone(),
            virtualization: Some(virtualization.clone()),
            cpu_temperature_c,
            cores,
            arch: architecture().into(),
            system: self.system.clone(),
            memory_total,
            memory_used,
            swap_total,
            swap_used,
            volumes: volumes(),
            uptime,
            country: country.code.clone(),
            public_ip: country.addresses.unwrap_or_default().primary(),
            public_ips: country.addresses,
            version: VERSION.into(),
        })
    }
}
fn os_name(release: &str) -> String {
    let mut pretty = "";
    let mut name = "";
    let mut version_id = "";
    let mut version = "";
    for (key, value) in release.lines().filter_map(|line| line.split_once('=')) {
        let value = value.trim().trim_matches(['\'', '"']);
        match key {
            "PRETTY_NAME" => pretty = value,
            "NAME" => name = value,
            "VERSION_ID" => version_id = value,
            "VERSION" => version = value,
            _ => {}
        }
    }
    let label = [pretty, name]
        .into_iter()
        .find(|v| !v.is_empty())
        .unwrap_or("Linux");
    let release_version = if version_id.is_empty() {
        version
    } else {
        version_id
    };
    let token = release_version.split_whitespace().next().unwrap_or("");
    let has_version = !token.is_empty()
        && label.match_indices(token).any(|(start, _)| {
            !label[..start].ends_with(char::is_alphanumeric)
                && !label[start + token.len()..].starts_with(char::is_numeric)
        });
    let system = if !release_version.is_empty() && !has_version {
        format!("{label} {release_version}")
    } else {
        label.to_owned()
    };
    system
        .chars()
        .filter(|c| !c.is_control())
        .take(128)
        .collect()
}
fn architecture() -> &'static str {
    match std::env::consts::ARCH {
        "x86_64" => "amd64",
        "aarch64" => "arm64",
        x => x,
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cpu_accounting_excludes_double_counted_guest() {
        let c = parse_cpu("cpu 100 20 30 400 50 6 7 8 90 10\ncpu0 0").unwrap();
        assert_eq!(c.total, 621);
        assert_eq!(c.idle, 450);
        assert!(parse_cpu("cpu -1 2 3 4 5 6 7 8").is_err());
    }
    #[test]
    fn steal_is_guest_wait_not_active_cpu() {
        let base = parse_cpu("cpu 100 0 0 400 0 0 0 10").unwrap();
        let next = parse_cpu("cpu 120 0 0 470 0 0 0 20").unwrap();
        assert_eq!(
            cpu_interval(Some(base), next, true, false),
            (Some(20.0), Some(10.0))
        );
        assert_eq!(cpu_interval(Some(base), next, false, false).1, None);
        let idle = parse_cpu("cpu 120 0 0 480 0 0 0 20").unwrap();
        assert_eq!(
            cpu_interval(Some(next), idle, true, false),
            (Some(0.0), Some(0.0))
        );
        assert_eq!(cpu_interval(Some(next), base, true, false).1, None);
        assert_eq!(cpu_interval(None, next, true, false).1, None);
        let legacy = parse_cpu("cpu 120 0 0 481").unwrap();
        assert_eq!(cpu_interval(Some(base), legacy, true, false).1, None);
        let unsupported = parse_cpu("cpu 120 0 0 481 0 0 0 0").unwrap();
        assert_eq!(cpu_interval(Some(legacy), unsupported, true, false).1, None);
    }
    #[test]
    fn zero_boot_counter_needs_two_valid_samples_and_advertised_support() {
        let first = parse_cpu("cpu 10 0 10 80 0 0 0 0").unwrap();
        let next = parse_cpu("cpu 20 0 10 90 0 0 0 0").unwrap();
        let missing = parse_cpu("cpu 10 0 10 80").unwrap();
        assert_eq!(
            cpu_interval(Some(first), next, true, true),
            (Some(50.0), Some(0.0))
        );
        assert_eq!(cpu_interval(Some(first), next, true, false).1, None);
        assert_eq!(cpu_interval(Some(first), next, false, true).1, None);
        assert_eq!(cpu_interval(None, next, true, true).1, None);
        assert_eq!(cpu_interval(Some(missing), next, true, true).1, None);
        assert_eq!(cpu_interval(Some(first), first, true, true).1, None);
        assert_eq!(cpu_interval(Some(next), first, true, true).1, None);
        let reset = Cpu {
            steal: Some(1),
            ..first
        };
        assert_eq!(cpu_interval(Some(reset), next, true, true).1, None);
    }
    #[test]
    fn cloud_guests_use_kernel_steal_but_containers_ignore_host_counters() {
        let first = parse_cpu("cpu 20 0 10 70 0 0 0 0").unwrap();
        let zero = parse_cpu("cpu 25 0 15 160 0 0 0 0").unwrap();
        let waited = parse_cpu("cpu 25 0 15 150 0 0 0 10").unwrap();
        for kind in ["amazon", "microsoft", "google", "xen"] {
            let vm = crate::wire::is_vm(kind);
            assert_eq!(cpu_interval(Some(first), waited, vm, false).1, Some(10.0));
            assert_eq!(cpu_interval(Some(first), zero, vm, false).1, None);
        }
        for kind in ["lxc", "lxc-libvirt", "docker", "physical"] {
            let vm = crate::wire::is_vm(kind);
            assert_eq!(cpu_interval(Some(first), waited, vm, true).1, None);
            assert_eq!(cpu_interval(Some(first), zero, vm, true).1, None);
        }
    }

    #[test]
    fn core_intervals_follow_linux_ids_and_exclude_steal() {
        let first = CpuSnapshot::parse(
            "cpu 0 0 0 0
cpu0 10 0 0 90 0 0 0 0
cpu2 5 0 0 95 0 0 0 0",
        )
        .unwrap();
        let next = CpuSnapshot::parse(
            "cpu 0 0 0 0
cpu2 25 0 0 165 0 0 0 10
cpu0 10 0 0 190 0 0 0 0
cpu3 7 0 0 42
intr 1",
        )
        .unwrap();
        assert_eq!(
            next.core_usage(Some(&first), true, true),
            vec![Some(0.0), None, Some(20.0), None]
        );
        assert_eq!(next.core_usage(None, true, true), vec![None; 4]);
        assert_eq!(first.core_usage(Some(&next), true, true), vec![None; 3]);
    }
    #[test]
    fn os_release_handles_missing_or_separate_versions() {
        assert_eq!(
            os_name(
                "NAME=Example Linux
VERSION_ID=12"
            ),
            "Example Linux 12"
        );
        assert_eq!(
            os_name(
                "PRETTY_NAME='Debian GNU/Linux 13 (trixie)'
VERSION_ID=13"
            ),
            "Debian GNU/Linux 13 (trixie)"
        );
        assert_eq!(os_name("PRETTY_NAME=Rolling Linux"), "Rolling Linux");
        assert_eq!(os_name("NAME=Linux19\nVERSION_ID=9"), "Linux19 9");
        assert_eq!(
            os_name("NAME=Example\nVERSION=12 (stable)"),
            "Example 12 (stable)"
        );
    }
    #[test]
    fn memory_available_fallback_and_swap() {
        assert_eq!(
            memory("MemTotal: 1000 kB\nMemAvailable: 400 kB\nSwapTotal: 200 kB\nSwapFree: 100 kB")
                .unwrap(),
            (1024000, 614400, 204800, 102400)
        );
        assert_eq!(
            memory("MemTotal: 100 kB\nMemFree: 20 kB\nBuffers: 10 kB\nCached: 30 kB").unwrap(),
            (102400, 40960, 0, 0)
        );
    }
    #[test]
    fn invalid_memory_does_not_wrap() {
        assert!(memory("MemTotal: 18446744073709551615 kB").is_err());
        assert_eq!(
            memory("MemTotal: 1 kB\nMemAvailable: 5 kB\nSwapTotal: 2 kB\nSwapFree: 3 kB").unwrap(),
            (1024, 0, 2048, 0)
        );
    }
    #[test]
    fn network_names_and_counters() {
        let n = parse_network(
            " lo: 42 0 0 0 0 0 0 0 42 0 0 0 0 0 0 0\n ens3: 4096 1 0 0 0 0 0 0 8192 1 0 0 0 0 0 0\n ../../bad: 1 0 0 0 0 0 0 0 2 0 0 0 0 0 0 0\n invalid: -1 0 0 0 0 0 0 0 5 0 0 0 0 0 0 0\n",
        );
        assert_eq!(n.len(), 1);
        assert_eq!(n["ens3"].rx, 4096);
        assert_eq!(n["ens3"].tx, 8192);
    }
    #[test]
    fn network_reset_and_replacement_never_spike() {
        assert_eq!(rate(4096, 2048, 2.0, true), Some(1024.0));
        for r in [
            rate(4, 5, 1.0, true),
            rate(5, 4, 0.0, true),
            rate(5, 4, 1.0, false),
            rate(u64::MAX, 0, 0.001, true),
        ] {
            assert_eq!(r, None);
        }
    }
    #[test]
    fn ipv4_ipv6_default_routes() {
        let d = default_interfaces(
            "eth0 00000000 0100000A 0003 0 0 100 00000000\neth1 00000000 0100000A 0003 0 0 20 00000000\n",
            "00000000000000000000000000000000 00 00000000000000000000000000000000 00 fe800000000000000000000000000001 00000010 00000000 00000000 00000003 ens6\n",
        );
        assert_eq!(d, HashSet::from(["eth1".into(), "ens6".into()]));
    }
    #[test]
    fn real_metrics_valid_and_network_first_sample_unknown() {
        let mut c = Collector::new();
        let m = c.sample(&Default::default()).unwrap();
        assert!(m.memory_total > 0 && m.memory_used <= m.memory_total);
        assert!(m.cores > 0);
        assert!(m.network.len() <= 64);
        for n in m.network {
            assert_eq!(n.rx_rate, None);
            assert_eq!(n.tx_rate, None);
        }
    }
}
