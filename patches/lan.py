# MC2 LAN patch for HyperHLE: broadcast -> unicast sweep, real getifaddrs.
import re
def sub1(s, old, new):
    assert s.count(old) == 1, ("not found/unique", old[:80])
    return s.replace(old, new)

# ---------- sys/socket.rs ----------
p = "src/libc/sys/socket.rs"
s = open(p).read()

helpers = r'''
// ===== MC2 LAN patch =====================================================
// iOS 14+ refuses UDP broadcasts from apps without Apple's multicast
// entitlement, which sideloaded apps cannot get. Games that find each other
// with a broadcast (Modern Combat 2 local Wi-Fi) are emulated by sending the
// packet as unicast to every address of the local subnet instead, and later
// to peers we've already heard from.
pub fn mc2_host_lan_ipv4() -> Option<(std::net::Ipv4Addr, std::net::Ipv4Addr)> {
    unsafe {
        let mut ifap: *mut ::libc::ifaddrs = std::ptr::null_mut();
        if ::libc::getifaddrs(&mut ifap) != 0 {
            return None;
        }
        let mut best: Option<(i32, std::net::Ipv4Addr, std::net::Ipv4Addr)> = None;
        let mut cur = ifap;
        while !cur.is_null() {
            let ifa = &*cur;
            cur = ifa.ifa_next;
            if ifa.ifa_addr.is_null() || ifa.ifa_netmask.is_null() || ifa.ifa_name.is_null() {
                continue;
            }
            if (*ifa.ifa_addr).sa_family as i32 != ::libc::AF_INET {
                continue;
            }
            let flags = ifa.ifa_flags as i32;
            if flags & ::libc::IFF_LOOPBACK != 0 || flags & ::libc::IFF_UP == 0 {
                continue;
            }
            let name = std::ffi::CStr::from_ptr(ifa.ifa_name).to_string_lossy().into_owned();
            let rank = if name == "en0" {
                3
            } else if name.starts_with("bridge") {
                2
            } else if name.starts_with("en") {
                1
            } else {
                continue;
            };
            let a = &*(ifa.ifa_addr as *const ::libc::sockaddr_in);
            let m = &*(ifa.ifa_netmask as *const ::libc::sockaddr_in);
            let ip = std::net::Ipv4Addr::from(u32::from_be(a.sin_addr.s_addr));
            let mask = std::net::Ipv4Addr::from(u32::from_be(m.sin_addr.s_addr));
            if best.map_or(true, |(r, _, _)| rank > r) {
                best = Some((rank, ip, mask));
            }
        }
        ::libc::freeifaddrs(ifap);
        best.map(|(_, ip, mask)| (ip, mask))
    }
}

struct Mc2LanState {
    peers: HashSet<std::net::Ipv4Addr>,
    last_sweep: HashMap<u16, std::time::Instant>,
}

fn mc2_lan_state() -> &'static std::sync::Mutex<Mc2LanState> {
    static STATE: std::sync::OnceLock<std::sync::Mutex<Mc2LanState>> =
        std::sync::OnceLock::new();
    STATE.get_or_init(|| {
        std::sync::Mutex::new(Mc2LanState {
            peers: HashSet::new(),
            last_sweep: HashMap::new(),
        })
    })
}

fn mc2_note_peer(addr: &SocketAddr) {
    if let SocketAddr::V4(v4) = addr {
        let ip = *v4.ip();
        if ip.is_private() || ip.is_link_local() {
            if let Some((own, _)) = mc2_host_lan_ipv4() {
                if own == ip {
                    return;
                }
            }
            if let Ok(mut st) = mc2_lan_state().lock() {
                if st.peers.insert(ip) {
                    log!("MC2 LAN: new peer {}", ip);
                }
            }
        }
    }
}

/// Returns true if this datagram was handled as an emulated broadcast.
fn mc2_emulate_broadcast(udp: &UdpSocket, buf: &[u8], dest: SocketAddrV4) -> bool {
    let Some((own, mask)) = mc2_host_lan_ipv4() else {
        log_dbg!("MC2 LAN: no Wi-Fi address, dropping broadcast");
        return true;
    };
    let own_n = u32::from(own);
    // Never sweep more than a /22 (1022 hosts).
    let mask_n = u32::from(mask) | 0xFFFF_FC00;
    let net = own_n & mask_n;
    let bcast = net | !mask_n;
    let d = u32::from(*dest.ip());
    if !(dest.ip().is_broadcast() || d == bcast) {
        return false;
    }
    let port = dest.port();
    let (do_sweep, peers) = {
        let mut st = mc2_lan_state().lock().unwrap();
        let now = std::time::Instant::now();
        let due = st
            .last_sweep
            .get(&port)
            .map_or(true, |t| now.duration_since(*t).as_millis() >= 1000);
        if due {
            st.last_sweep.insert(port, now);
        }
        (due, st.peers.iter().copied().collect::<Vec<_>>())
    };
    if do_sweep {
        for h in 1..(!mask_n) {
            let ip = std::net::Ipv4Addr::from(net | h);
            let _ = udp.send_to(buf, SocketAddrV4::new(ip, port));
        }
    } else {
        // Our own copy, like a real broadcast, plus every known peer.
        let _ = udp.send_to(buf, SocketAddrV4::new(own, port));
        for ip in peers {
            let _ = udp.send_to(buf, SocketAddrV4::new(ip, port));
        }
    }
    true
}
// ===== end MC2 LAN patch =================================================
'''
anchor = "#[derive(Copy, Clone, Debug)]\n#[repr(C, packed)]\n#[allow(non_camel_case_types)]\npub struct fd_set {"
s = sub1(s, anchor, helpers + "\n" + anchor)

# sendto: emulate broadcast before the normal send
old = "            let buf = env.mem.bytes_at(buffer.cast(), length);\n            match udp_socket.send_to(buf, socket_address) {"
new = ("            let buf = env.mem.bytes_at(buffer.cast(), length);\n"
       "            if mc2_emulate_broadcast(udp_socket, buf, socket_address) {\n"
       "                buf.len()\n"
       "            } else {\n"
       "            match udp_socket.send_to(buf, socket_address) {")
s = sub1(s, old, new)
old = '                Err(e) => panic!("sendto: Socket {socket} encountered IO error: {e}"),\n            }\n'
new = ('                Err(e) => {\n'
       '                    log!("sendto: socket {} to {:?} failed: {}", socket, socket_address, e);\n'
       '                    set_errno(env, ENETUNREACH);\n'
       '                    return -1;\n'
       '                }\n'
       '            }\n'
       '            }\n')
s = sub1(s, old, new)
# the lazy-creation asserts must not abort for subnet broadcasts
s = sub1(s, "            if socket_address.ip().is_broadcast() {\n                assert!(udp_socket.local_addr().unwrap().ip().is_unspecified());\n            }\n", "")

# recvfrom: learn peers, no panic on errors
old = '                Err(e) => panic!("recvfrom: UDP socket {socket} encountered IO error: {e}"),\n            };\n'
new = ('                Err(e) => {\n'
       '                    log!("recvfrom: UDP socket {} error: {}", socket, e);\n'
       '                    set_errno(env, EAGAIN);\n'
       '                    return -1;\n'
       '                }\n'
       '            };\n'
       '            mc2_note_peer(&addr);\n')
s = sub1(s, old, new)
open(p, "w").write(s)

# ---------- ifaddrs.rs: expose the real Wi-Fi address as en0 ----------
p = "src/libc/ifaddrs.rs"
s = open(p).read()
i = s.index("fn getifaddrs(env: &mut Environment")
j = s.index("\n}\n", s.index("fn freeifaddrs(", i)) + 3
s = s[:i] + r'''fn getifaddrs(env: &mut Environment, ifap: MutPtr<MutPtr<ifaddrs>>) -> i32 {
    if ifap.is_null() {
        return -1;
    }
    let Some((ip, mask)) = crate::libc::sys::socket::mc2_host_lan_ipv4() else {
        env.mem.write(ifap, MutPtr::null());
        return 0;
    };
    let bcast = std::net::Ipv4Addr::from(u32::from(ip) | !u32::from(mask));
    use crate::libc::sys::socket::sockaddr;
    let name = env.mem.alloc_and_write_cstr(b"en0");
    let addr = env.mem.alloc_and_write(sockaddr::from_ipv4_parts(ip.octets(), 0));
    let netmask = env.mem.alloc_and_write(sockaddr::from_ipv4_parts(mask.octets(), 0));
    let broad = env.mem.alloc_and_write(sockaddr::from_ipv4_parts(bcast.octets(), 0));
    let node = env.mem.alloc_and_write(ifaddrs {
        ifa_next: MutPtr::null(),
        ifa_name: name.cast_const(),
        // IFF_UP | IFF_BROADCAST | IFF_RUNNING | IFF_MULTICAST
        ifa_flags: 0x1 | 0x2 | 0x40 | 0x8000,
        ifa_addr: addr.to_bits(),
        ifa_netmask: netmask.to_bits(),
        ifa_broadaddr: broad.to_bits(),
        ifa_data: 0,
    });
    log_dbg!("getifaddrs() => en0 {}", ip);
    env.mem.write(ifap, node);
    0
}

fn freeifaddrs(env: &mut Environment, ifa: MutPtr<ifaddrs>) {
    let mut cur = ifa;
    while !cur.is_null() {
        let node = env.mem.read(cur);
        let next = node.ifa_next;
        let name = node.ifa_name;
        let (a, m, b) = (node.ifa_addr, node.ifa_netmask, node.ifa_broadaddr);
        if !name.is_null() {
            env.mem.free(name.cast_mut().cast());
        }
        for p in [a, m, b] {
            if p != 0 {
                env.mem.free(crate::mem::MutVoidPtr::from_bits(p));
            }
        }
        env.mem.free(cur.cast());
        cur = next;
    }
}
''' + s[j:]
open(p, "w").write(s)
print("LAN patch ok")
