from ara.scrub.secrets import Scrubber


def test_code_keeps_non_literal_assignments():
    s = Scrubber()
    code = 'token = serializer.dumps(obj)\nsecret_key = "s3cr3t-value-123"\n'
    out = s.scrub(code, code=True)
    assert "serializer.dumps(obj)" in out.text
    assert "s3cr3t-value-123" not in out.text


def test_config_unquoted_values_masked():
    out = Scrubber().scrub("db:\n  password: hunter2isbad\n")
    assert "hunter2isbad" not in out.text


def test_placeholders_kept():
    out = Scrubber().scrub('password: "${DB_PASSWORD}"\n')
    assert "${DB_PASSWORD}" in out.text


def test_known_token_formats_and_line_count():
    text = "a\n-----BEGIN RSA PRIVATE KEY-----\nAAA\nBBB\n-----END RSA PRIVATE KEY-----\nghp_" + "x" * 36 + "\n"
    out = Scrubber().scrub(text)
    assert "AAA" not in out.text and "ghp_" not in out.text
    assert out.text.count("\n") == text.count("\n")


def test_secret_files():
    assert Scrubber.is_secret_file("config/.env")
    assert Scrubber.is_secret_file("keys/server.pem")
    assert not Scrubber.is_secret_file("src/env.ts")


def test_pii_optional():
    assert "a@b.com" in Scrubber(pii=False).scrub("mail a@b.com").text
    assert "a@b.com" not in Scrubber(pii=True).scrub("mail a@b.com").text
