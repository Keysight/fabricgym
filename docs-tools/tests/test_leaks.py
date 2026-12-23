from fabricgym_docs.leaks import scan


def test_private_addresses_and_emails_are_found():
    pages = {
        "a.md": "host 10.1.2.3 and 192.168.0.9\nmail ops@acme-corp.net\n",
        "b.md": "documentation range 192.0.2.10 is fine; 172.31.255.1 is not\n",
    }
    found = scan(pages)
    assert any("a.md:1" in f and "10.1.2.3" in f for f in found)
    assert any("a.md:1" in f and "192.168.0.9" in f for f in found)
    assert any("a.md:2" in f and "@" in f for f in found)
    assert any("b.md:1" in f and "172.31.255.1" in f for f in found)
    assert not any("192.0.2.10" in f for f in found)


def test_example_domains_and_versions_pass():
    text = "user@example.com, bind 0.0.0.0, v10.0.0.1-rc and 1.2.3.4.5\n"
    assert scan({"a.md": text}) == []


def test_address_at_end_of_sentence_is_found():
    assert scan({"a.md": "The host is 10.1.2.3.\n"})
    assert scan({"a.md": "see 1.2.3.4.5 here\n"}) == []


def test_lookalike_example_domain_is_found():
    assert scan({"a.md": "a@evilexample.com\n"})
    assert scan({"a.md": "a@mail.example.com\n"}) == []


def test_a_fabric_at_site_file_name_is_not_an_email():
    """`<fabric>@<site>.yaml` names a deployed topology. No real address ends
    in a data-file suffix, but `.md` and `.py` are country domains, so those
    still count."""
    for name in ("leaf-spine@lab-a.yaml", "rack@site.yml", "f@s.json", "f@s.toml"):
        assert scan({"a.md": f"--topology fabric/deployed/{name}\n"}) == [], name
    assert scan({"a.md": "a@lab.md\n"})
    assert scan({"a.md": "a@lab.py\n"})


def test_cgnat_addresses_are_found():
    """100.64.0.0/10 is shared address space, which Python does not count as
    private, and where a lab behind a carrier NAT lives."""
    assert scan({"a.md": "the chassis at 100.64.12.7\n"})
    assert scan({"a.md": "public 100.128.0.1\n"}) == []


def test_ipv6_addresses_are_found_except_documentation_and_loopback():
    """Lab IPv6 is rarely behind a NAT, so a global address is as revealing as
    a ULA or link-local one: every IPv6 address is reported except loopback,
    the unspecified address and the RFC 3849 documentation range."""
    for addr in ("fd12:3456::7", "fe80::1%eth0", "2606:4700:10::6814:1", "2001:0db9::1"):
        assert scan({"a.md": f"reach it at {addr}.\n"}), addr
    for text in ("bind ::1 or ::", "see 2001:db8::42 and 2001:DB8:0:1::5/64"):
        assert scan({"a.md": text + "\n"}) == [], text


def test_code_that_looks_like_ipv6_is_not_an_address():
    for text in (
        "std::vector and Foo::bar",
        "xs[::2] and a::b",
        "at 12:30:45 sharp",
        "mac aa:bb:cc:dd:ee:ff",
        "dead::beef",
    ):
        assert scan({"a.md": text + "\n"}) == [], text


def test_a_python_slice_is_not_an_ipv6_address():
    for text in ("pairs = zip(hosts[0::2], hosts[1::2])", "xs[10::20]"):
        assert scan({"a.md": text + "\n"}) == [], text
    assert scan({"a.md": "curl http://[fd00::1]:8080/\n"})


def test_a_range_in_cidr_form_names_no_host():
    """A network address with its prefix names a range, which reveals nothing;
    a host address with a prefix still does."""
    for text in ("shared space 100.64.0.0/10", "RFC 1918's 10.0.0.0/8 and 192.168.0.0/16"):
        assert scan({"a.md": text + "\n"}) == [], text
    assert scan({"a.md": "the leaf at 10.1.2.3/24\n"})
    assert scan({"a.md": "the leaf at 10.1.2.0/24 and 10.1.2.3\n"})
