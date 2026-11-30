# ruff: noqa
"""Moved verbatim from tests/test_pipeline.py (phase 31); shared preamble injected."""

from __future__ import annotations

from support import pipeline_preamble as _pipeline

globals().update({name: value for name, value in vars(_pipeline).items() if not name.startswith("__")})

def test_overlapping_employment_periods_not_double_counted() -> None:
    cand = Candidate(
        first_name="Sam",
        last_name="Lee",
        experience=[
            Experience(company="Alpha", title="Dev", start="2023-01", end="2024-12"),
            Experience(company="Beta", title="Consultant", start="2023-06", end="2024-06"),
        ],
    )
    years = cand.estimated_years_experience(today=date(2026, 1, 1))
    assert years == pytest.approx(2.0, abs=0.05)


def test_cache_key_invalidates_on_prompt_schema_or_model_change() -> None:
    k1 = _cache_fingerprint("abc", Candidate, "prompt-v1", "qwen3:14b")
    k2 = _cache_fingerprint("abc", Candidate, "prompt-v2", "qwen3:14b")
    k3 = _cache_fingerprint("abc", Candidate, "prompt-v1", "qwen3:32b")
    k4 = _cache_fingerprint("abc", Job, "prompt-v1", "qwen3:14b")
    assert len({k1, k2, k3, k4}) == 4


def test_deduplicate_jobs_preserves_distinct_vacancies_and_prioritizes_indeed() -> None:
    jobs = [
        {
            "site": "linkedin",
            "title": "AI Engineer",
            "company": "YuJa",
            "location": "Toronto, ON",
            "job_url": "https://li.test/1",
        },
        {
            "site": "indeed",
            "title": "AI Engineer",
            "company": "YuJa",
            "location": "Toronto, ON, CA",
            "job_url": "https://ind.test/1",
        },
        {
            "site": "indeed",
            "id": "job-van",
            "title": "AI Engineer",
            "company": "YuJa",
            "location": "Vancouver, BC",
            "job_url": "https://ind.test/2",
        },
    ]
    deduped = deduplicate_jobs(jobs)
    assert len(deduped) == 2
    assert deduped[0]["site"] == "indeed"
    assert {j["location"] for j in deduped} == {"Toronto, ON, CA", "Vancouver, BC"}


def test_deduplicate_jobs_collapses_parent_and_division_cross_board_duplicates() -> None:
    jobs = [
        {
            "site": "linkedin",
            "title": "Associate, AI Engineer",
            "company": "NorthStar Financial Group",
            "location": "Toronto, ON",
            "job_url": "https://www.linkedin.test/jobs/view/4494654967",
            "description": "Build production AI systems.",
        },
        {
            "site": "indeed",
            "title": "Associate, AI Engineer",
            "company": "NorthStar Capital Markets",
            "location": "Toronto, ON, CA",
            "job_url": "https://ca.indeed.test/viewjob?jk=abc123",
            "job_url_direct": "https://northstar.wd3.myworkdayjobs.test/en-US/External/job/Toronto-ON-CAN/Associate--AI-Engineer_R260032553",
            "description": "Build production AI systems.",
        },
        {
            "site": "linkedin",
            "title": "Associate, AI Engineer",
            "company": "Crestline Capital Markets",
            "location": "Toronto, ON",
            "job_url": "https://www.linkedin.test/jobs/view/9999999999",
            "description": "Distinct employer sharing division suffix.",
        },
        {
            "site": "indeed",
            "title": "Associate, AI Engineer",
            "company": "National Bank",
            "location": "Toronto, ON",
            "job_url": "https://ca.indeed.test/viewjob?jk=natbank1",
            "description": "Generic-root employer 1.",
        },
        {
            "site": "linkedin",
            "title": "Associate, AI Engineer",
            "company": "National Trust",
            "location": "Toronto, ON",
            "job_url": "https://www.linkedin.test/jobs/view/8888888888",
            "description": "Generic-root employer 2.",
        },
    ]
    deduped = deduplicate_jobs(jobs)
    assert len(deduped) == 4
    northstar_matches = [j for j in deduped if "NorthStar" in j["company"]]
    assert len(northstar_matches) == 1
    assert northstar_matches[0]["site"] == "indeed"
    assert "myworkdayjobs.test" in northstar_matches[0]["job_url_direct"]
    assert {j["company"] for j in deduped} == {
        "NorthStar Capital Markets",
        "Crestline Capital Markets",
        "National Bank",
        "National Trust",
    }


def test_few_shot_prompts_format_with_json_braces_and_valid_examples() -> None:
    assert _SAMPLE_TAILORED_RESUME.validate_against(_SAMPLE_CANDIDATE) == []
    assert _SAMPLE_COVER_LETTER.validate_against(_SAMPLE_CANDIDATE) == []

    assert "{" in RESUME_EXTRACTION_PROMPT.format(current_date="2026-11-24", resume_text="Text", links="[]")
    assert "{" in JOB_EXTRACTION_PROMPT.format(current_date="2026-11-24", job_url="https://t.test", job_text="Job")
    assert "{" in SEARCH_QUERY_PROMPT.format(candidate_defaults='{"city":"Toronto"}', query="AI Engineer")
    tailor_args = {
        "candidate_context": '{"skills":["SQL"]}',
        "interests": "analytics",
        "job_context": '{"title":"Analyst"}',
        "match_json": '{"score":90}',
    }
    assert "{" in TAILOR_RESUME_PROMPT.format(**tailor_args)
    assert "{" in TAILOR_COVER_LETTER_PROMPT.format(**tailor_args)
    assert "{" in REPAIR_DOCUMENT_PROMPT.format(
        errors="- Fix 1", candidate_context="{}", interests="analytics", job_context="{}", previous_json="{}"
    )


def test_form_filler_deterministic_sensitive_and_batched_llm() -> None:
    assert "{" in FORM_FILL_PROMPT.format(candidate_context="{}", job_context="{}", fields_json="[]")

    cand = _SAMPLE_CANDIDATE.model_copy(update={"email": "alex@example.test", "phone_number": "403-555-0100"})
    job = Job(title="Operations Analyst", company="Prairie Freight Co.", job_url="https://example.test/apply")

    fields = [
        FormField(selector="#fname", label="First Name", field_type="text", required=True),
        FormField(selector="#email", label="Email Address", field_type="text", required=True),
        FormField(selector="#resume", label="Upload Resume", field_type="file", required=True),
        FormField(selector="#eeo", label="Gender / Race", field_type="select", options=["Decline"], required=False),
        FormField(
            selector="#sql", label="Hands-on SQL experience?", field_type="radio", options=["Yes", "No"], required=True
        ),
    ]
    assert match_standard_field(fields[0], cand).value == "Alex"  # type: ignore[union-attr]
    assert match_standard_field(fields[4], cand) is None

    browser = _FakeBrowser(fields)
    llm = _FakeLLM([FormFillPlan(answers=[FieldAnswer(selector="#sql", value="Yes", needs_human=False)])])

    record = asyncio.run(fill_application(job, cand, browser=browser, llm=llm, resume_pdf="/tmp/resume.pdf"))
    assert record.status == "ready"
    assert browser.opened == ["https://example.test/apply"]
    assert browser.filled == {"#fname": "Alex", "#email": "alex@example.test", "#sql": "Yes", "#eeo": "Decline"}
    assert browser.uploaded == {"#resume": "/tmp/resume.pdf"}
    assert "Gender / Race" not in record.unanswered_fields
    assert len(llm.calls) == 1


def test_icloud_mcp_verification_reader_ignores_old_uids_and_parses_code_and_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    code, url = extract_verification_details(
        "Verify your Priceline Workday account",
        "Your verification code is: 849201.\nOr click https://priceline.wd1.myworkdayjobs.com/verify?token=xyz.",
        site_key="priceline.wd1.myworkdayjobs.com",
    )
    assert code == "849201"
    assert url == "https://priceline.wd1.myworkdayjobs.com/verify?token=xyz"

    fake_icloud = FastMCP("icloud")

    @fake_icloud.tool()
    def list_folders() -> list[dict[str, str]]:
        return [{"name": "INBOX"}, {"name": "Junk"}]

    @fake_icloud.tool()
    def list_mail(folder: str = "INBOX", since_date: str = "", limit: int = 50) -> list[dict[str, Any]]:
        if folder == "INBOX":
            return [
                {
                    "uid": 100,
                    "date": "2026-11-25",
                    "from": "old@priceline.wd1.myworkdayjobs.com",
                    "subject": "Verification code: 000000",
                    "snippet": "Old email before baseline",
                },
                {
                    "uid": 101,
                    "date": "2026-11-26",
                    "from": "newsletter@example.com",
                    "subject": "Weekly digest",
                    "snippet": "Unsubscribe here",
                },
                {
                    "uid": 102,
                    "date": "2026-11-26",
                    "from": "Priceline Careers <noreply@myworkday.com>",
                    "subject": "Please verify your email address",
                    "snippet": "Click to confirm your Priceline account",
                },
            ]
        return []

    @fake_icloud.tool()
    def get_message(uid: int, folder: str = "INBOX") -> dict[str, Any] | None:
        if uid == 102 and folder == "INBOX":
            return {
                "uid": 102,
                "date": "2026-11-26",
                "from": "Priceline Careers <noreply@myworkday.com>",
                "subject": "Please verify your email address",
                "snippet": "Click to confirm",
                "body": (
                    "Hello,\nClick the link below to verify your account:\n"
                    "https://priceline.wd1.myworkdayjobs.com/en-US/Priceline/userVerify?t=abc123\n"
                ),
            }
        return None

    @asynccontextmanager
    async def session_factory() -> Any:
        async with FastMCPClient(fake_icloud) as client:
            yield client

    reader = ICloudMcpVerificationReader(username="alex@icloud.com", session_factory=session_factory)
    assert reader.provider_name() == "icloud-mcp"
    baseline = asyncio.run(reader.snapshot_inbox_state())
    assert baseline == {"INBOX": 102}

    result = asyncio.run(
        reader.wait_for_verification(
            baseline_uids={"INBOX": 100},
            site_key="priceline.wd1.myworkdayjobs.com",
            company="Priceline.com",
            timeout_seconds=1.0,
            poll_interval=0.0,
        )
    )
    assert result is not None
    assert result.uid == 102
    assert result.verification_url == "https://priceline.wd1.myworkdayjobs.com/en-US/Priceline/userVerify?t=abc123"


def test_workday_create_account_saves_credentials_verifies_email_and_reuses_sign_in(tmp_path: Path) -> None:
    cand = _SAMPLE_CANDIDATE.model_copy(update={"email": "alex@icloud.com"})
    job_url = "https://priceline.wd1.myworkdayjobs.com/en-US/Priceline/job/Toronto/Associate-Java_R5934"
    job = Job(title="Associate Java Full-Stack Developer", company="Priceline.com", job_url=job_url)
    creds = _temp_credential_vault(tmp_path)

    # Run 1: Create Account -> iCloud confirmation link -> Autofill resume -> My Information
    browser1 = _FakeBrowser(
        steps=[
            [FormField(selector="#wd-file", label="Autofill with Resume", field_type="file", required=False)],
            [FormField(selector="#fname", label="First Name*", field_type="text", required=True)],
        ],
        auth_screens=["create_account", "email_verification"],
    )
    verifier1 = _FakeEmailVerifier(
        EmailVerification(
            uid=205,
            subject="Verify your email",
            verification_url="https://priceline.wd1.myworkdayjobs.com/en-US/Priceline/userVerify?t=ok",
        )
    )
    rec1 = asyncio.run(
        fill_application(
            job,
            cand,
            browser=browser1,
            llm=_FakeLLM([]),
            resume_pdf="/tmp/resume.pdf",
            credentials=creds,
            email_verifier=verifier1,
        )
    )
    assert verifier1.snapshots == 0 and verifier1.wait_calls == []
    assert len(browser1.created_accounts) == 1
    created_email, created_pw = browser1.created_accounts[0]
    assert created_email == "alex@icloud.com"
    assert browser1.opened_verification_links == []
    assert browser1.uploaded == {} and browser1.filled == {}
    assert "Email verification required" in rec1.unanswered_fields[0]

    saved_cred = creds.get("priceline.wd1.myworkdayjobs.com", "alex@icloud.com")
    assert saved_cred is not None and saved_cred.password == created_pw and saved_cred.verified is False

    # Run 2: Returning visit lands on Create Account or Sign In -> automatically uses stored credential
    browser2 = _FakeBrowser(
        steps=[[FormField(selector="#fname", label="First Name*", field_type="text", required=True)]],
        auth_screens=["create_account"],
    )
    rec2 = asyncio.run(
        fill_application(
            job,
            cand,
            browser=browser2,
            llm=_FakeLLM([]),
            resume_pdf="/tmp/resume.pdf",
            credentials=creds,
            email_verifier=verifier1,
        )
    )
    assert browser2.switched_auth_modes == ["sign_in"]
    assert browser2.signed_in_accounts == [("alex@icloud.com", created_pw)]
    assert browser2.created_accounts == []
    assert browser2.filled == {"#fname": "Alex"}
    assert rec2.unanswered_fields == []

    # Run 3: Code-based email confirmation + cleanup if account already exists
    browser3 = _FakeBrowser(
        steps=[[FormField(selector="#fname", label="First Name*", field_type="text", required=True)]],
        auth_screens=["create_account", "email_verification"],
    )
    other_job = job.model_copy(update={"job_url": "https://bmo.wd3.myworkdayjobs.com/en-US/External/job/R260"})
    verifier3 = _FakeEmailVerifier(EmailVerification(uid=300, subject="Code", code="654321"))
    rec3 = asyncio.run(
        fill_application(
            other_job,
            cand,
            browser=browser3,
            llm=_FakeLLM([]),
            resume_pdf="/tmp/resume.pdf",
            credentials=creds,
            email_verifier=verifier3,
        )
    )
    assert browser3.submitted_codes == [] and verifier3.wait_calls == []
    assert browser3.filled == {}
    assert "Email verification required" in rec3.unanswered_fields[0]

    browser4 = _FakeBrowser(
        steps=[],
        auth_screens=["create_account"],
        create_account_result=("already_exists", "An account with this email already exists"),
    )
    dup_job = job.model_copy(update={"job_url": "https://td.wd3.myworkdayjobs.com/en-US/TD/job/R152"})
    rec4 = asyncio.run(
        fill_application(
            dup_job,
            cand,
            browser=browser4,
            llm=_FakeLLM([]),
            resume_pdf="/tmp/resume.pdf",
            credentials=creds,
            email_verifier=verifier3,
        )
    )
    assert creds.get("td.wd3.myworkdayjobs.com", "alex@icloud.com") is None
    assert any("already exists" in item.casefold() for item in rec4.unanswered_fields)


def test_icloud_command_expansion_read_only_env_and_url_security(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("ICLOUD_MCP_COMMAND", "~/.local/bin/icloud-mcp --verbose")
    monkeypatch.setenv("ICLOUD_ENABLE_WRITES", "1")
    monkeypatch.setenv("ICLOUD_USERNAME", "alex@icloud.com")

    cmd, args = resolve_icloud_mcp_command()
    assert cmd == str(Path("~/.local/bin/icloud-mcp").expanduser())
    assert args == ["--verbose"]

    reader = ICloudMcpVerificationReader()
    params = reader.build_server_params()
    assert params.env is not None
    assert params.env["ICLOUD_ENABLE_WRITES"] == "0"
    assert params.env["ICLOUD_USERNAME"] == "alex@icloud.com"

    # Rejects insecure http://, non-verify site_host links, and off-domain/spoofed verify links
    code, url = extract_verification_details(
        "Verify account",
        (
            "http://priceline.wd1.myworkdayjobs.com/verify?t=1\n"
            "https://priceline.wd1.myworkdayjobs.com/en-US/Priceline/careers\n"
            "https://priceline.evil.test/verify?t=2\n"
            "https://auth.myworkday.com/confirm?t=3\n"
        ),
        site_key="priceline.wd1.myworkdayjobs.com",
    )
    assert code is None
    assert url == "https://auth.myworkday.com/confirm?t=3"


@pytest.mark.parametrize(
    ("email", "expected"),
    [
        ("alex@gmail.com", "gmail"),
        ("  Alex+ats@GoogleMail.COM ", "gmail"),
        ("Alex Chen <alex@gmail.com>", "gmail"),
        ("alex@icloud.com", "icloud"),
        ("alex@me.com", "icloud"),
        ("alex@mac.com", "icloud"),
        ("alex@sub.gmail.com", "unsupported"),
        ("alex@outlook.com", "unsupported"),
        ("alex@yahoo.com", "unsupported"),
        ("alex@company.ca", "unsupported"),
        (None, "unsupported"),
        ("", "unsupported"),
        ("   ", "unsupported"),
        ("not-an-email", "unsupported"),
        ("@gmail.com", "unsupported"),
        ("a@b@gmail.com", "unsupported"),
        ("alex @gmail.com", "unsupported"),
    ],
)
def test_detect_email_provider(email: str | None, expected: EmailProvider) -> None:
    assert detect_email_provider(email) == expected


def test_email_mcp_schemas_and_provisioner_ports() -> None:
    gmail_cfg = EmailMcpConfig(
        provider="gmail",
        email="alex@gmail.com",
        gmail_oauth_path="/tmp/gcp-oauth.keys.json",
        gmail_credentials_path="/tmp/credentials.json",
    )
    assert gmail_cfg.icloud_keyring_service == "icloud-mcp"

    status = EmailSetupStatus(
        provider="gmail",
        email="alex@gmail.com",
        ready=True,
        config=gmail_cfg,
    )
    assert status.ready is True
    assert status.missing == []
    assert status.instructions == []
    assert status.config is not None and status.config.provider == "gmail"

    with pytest.raises(ValidationError):
        EmailMcpConfig(provider="unsupported", email="alex@outlook.com")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        EmailMcpConfig(provider="icloud", email="")

    class _FakeProvisioner:
        def inspect(self, email: str | None, override: EmailMcpConfig | None = None) -> EmailSetupStatus:
            if override is not None:
                return EmailSetupStatus(provider=override.provider, email=override.email, ready=True, config=override)
            provider = detect_email_provider(email)
            return EmailSetupStatus(provider=provider, email=email or "", ready=provider != "unsupported")

        def build_reader(self, config: EmailMcpConfig) -> VerificationEmailReader:
            return _FakeEmailVerifier(
                EmailVerification(uid=1, subject="Verify", code="123456"),
                email=config.email,
                provider=f"{config.provider}-mcp",
            )

    prov: EmailMcpProvisioner = _FakeProvisioner()
    inspected = prov.inspect("alex@gmail.com")
    assert inspected.provider == "gmail" and inspected.ready is True
    reader = prov.build_reader(gmail_cfg)
    assert reader.provider_name() == "gmail-mcp"
    assert reader.account_email() == "alex@gmail.com"
    baseline = asyncio.run(reader.snapshot_inbox_state())
    assert baseline == {"INBOX": 100}
    res = asyncio.run(reader.wait_for_verification(baseline_uids={"seen_ids": ["msg-1"]}))
    assert res is not None and res.code == "123456"


def test_extract_verification_details_html_entities_and_style_stripping() -> None:
    html_link_email = """
    <html>
      <head>
        <style type="text/css">
          body { color: #123456; font-size: 16px; width: 10000px; }
          /* verification code: 999999 */
          .otp {
            654321
          }
        </style>
        <script>var otp = "888888";</script>
      </head>
      <!-- code: 777777 -->
      <body>
        <img src="https://priceline.wd1.myworkdayjobs.com/track/open?auth=12345" width="1" height="1" />
        <div style="margin: 10000px; color: #abcdef;">
          <p>Click below to verify your Workday account:</p>
          <a href="https://priceline.wd1.myworkdayjobs.com/en-US/Priceline/userVerify?t=abc&amp;sig=xyz&amp;copy=1">
            Verify Email
          </a>
          <a href="https://evil.test/verify?t=spoof">Evil Verify</a>
        </div>
      </body>
    </html>
    """
    code, url = extract_verification_details(
        "Verify your Priceline account",
        html_link_email,
        site_key="priceline.wd1.myworkdayjobs.com",
    )
    assert code is None
    assert url == "https://priceline.wd1.myworkdayjobs.com/en-US/Priceline/userVerify?t=abc&sig=xyz&copy=1"

    html_otp_email = """
    <html>
      <head><style>.pin { color: #112233; width: 10000; }</style></head>
      <body>
        <p>Your confirmation code is:</p>
        <div style="font-size: 24px;"><strong>482910</strong></div>
        <a href="https://priceline.wd1.myworkdayjobs.com/u/opaque-token">Confirm Email</a>
      </body>
    </html>
    """
    otp_code, opaque_url = extract_verification_details(
        "Confirmation code",
        html_otp_email,
        site_key="priceline.wd1.myworkdayjobs.com",
    )
    assert otp_code == "482910"
    assert opaque_url == "https://priceline.wd1.myworkdayjobs.com/u/opaque-token"

    bracketed_code, bracketed_url = extract_verification_details(
        "Verify",
        "Code is <code>482910</code>\nLink: <https://priceline.wd1.myworkdayjobs.com/verify?t=1&amp;m=2>",
        site_key="priceline.wd1.myworkdayjobs.com",
    )
    assert bracketed_code == "482910"
    assert bracketed_url == "https://priceline.wd1.myworkdayjobs.com/verify?t=1&m=2"

    # Regression: semicolon-less legacy entities (&reg=, &copy=, &sect=, &lt=) stay intact,
    # entities inside attributes/scripts (title="1 &gt; 0", &lt;/script&gt;) do not break tag parsing,
    # data-href does not hijack href, and </style >/</script > with trailing spaces are stripped.
    edge_html = """
    <html>
      <head>
        <style>.x { 111111 }</style >
        <script>const tag = "&lt;/script&gt;"; const fakeOtp = 222222;</script >
      </head>
      <body>
        <a
          data-href="https://priceline.wd1.myworkdayjobs.com/verify?t=wrong"
          title="1 &gt; 0"
          href="https://priceline.wd1.myworkdayjobs.com/userVerify?t=ok&amp;reg=1&copy=2&section=confirm&not=0&lt=1"
          x-href="https://priceline.wd1.myworkdayjobs.com/verify?t=also_wrong"
        >
          Verify &amp; Confirm
        </a>
        <p>Plain fallback: https://priceline.wd1.myworkdayjobs.com/auth?reg=1&copy=2&amp;sig=3</p>
      </body>
    </html>
    """
    edge_code, edge_url = extract_verification_details(
        "Verify &amp; Confirm",
        edge_html,
        site_key="priceline.wd1.myworkdayjobs.com",
    )
    assert edge_code is None
    assert edge_url == "https://priceline.wd1.myworkdayjobs.com/userVerify?t=ok&reg=1&copy=2&section=confirm&not=0&lt=1"

    plain_legacy_code, plain_legacy_url = extract_verification_details(
        "Verify",
        "Confirm at https://priceline.wd1.myworkdayjobs.com/verify?t=1&reg=2&copy=3&section=4&not=5&lt=6",
        site_key="priceline.wd1.myworkdayjobs.com",
    )
    assert plain_legacy_code is None
    assert plain_legacy_url == "https://priceline.wd1.myworkdayjobs.com/verify?t=1&reg=2&copy=3&section=4&not=5&lt=6"


def test_auth_gate_4hop_exception_resilience_and_unseeded_verify_guard(tmp_path: Path) -> None:
    cand = _SAMPLE_CANDIDATE.model_copy(update={"email": "alex@icloud.com"})
    job = Job(
        title="Associate Developer",
        company="Priceline",
        job_url="https://priceline.wd1.myworkdayjobs.com/en-US/Priceline/job/R1",
    )
    creds = _temp_credential_vault(tmp_path)
    verifier = _FakeEmailVerifier(
        EmailVerification(
            uid=50,
            subject="Verify your account",
            verification_url="https://priceline.wd1.myworkdayjobs.com/verify?t=ok",
        )
    )

    # 4-hop sequence: sign_in -> create_account -> email_verification -> sign_in -> form
    browser_4hop = _FakeBrowser(
        steps=[[FormField(selector="#fname", label="First Name*", field_type="text", required=True)]],
        auth_screens=["sign_in", "create_account", "email_verification", "sign_in"],
    )
    rec_4hop = asyncio.run(
        fill_application(
            job,
            cand,
            browser=browser_4hop,
            llm=_FakeLLM([]),
            credentials=creds,
            email_verifier=verifier,
        )
    )
    assert "Email verification required" in rec_4hop.unanswered_fields[0]
    assert browser_4hop.switched_auth_modes == ["create_account"]
    assert len(browser_4hop.created_accounts) == 1
    assert browser_4hop.signed_in_accounts == []
    assert browser_4hop.filled == {}

    # Unseeded email_verification screen mid-run without fresh inbox baseline pauses cleanly
    browser_unseeded = _FakeBrowser(steps=[], auth_screens=["email_verification"])
    rec_unseeded = asyncio.run(
        fill_application(
            job,
            cand,
            browser=browser_unseeded,
            llm=_FakeLLM([]),
            credentials=creds,
            email_verifier=verifier,
        )
    )
    assert any("verification required" in item.casefold() for item in rec_unseeded.unanswered_fields)

    # Playwright timeout/exception inside submit_sign_in degrades cleanly to unanswered_fields
    class _TimeoutBrowser(_FakeBrowser):
        async def submit_sign_in(self, email: str, password: str) -> tuple[str, str]:
            raise TimeoutError("Locator timed out")

    browser_err = _TimeoutBrowser(steps=[], auth_screens=["sign_in"])
    rec_err = asyncio.run(
        fill_application(
            job,
            cand,
            browser=browser_err,
            llm=_FakeLLM([]),
            credentials=creds,
            email_verifier=verifier,
        )
    )
    assert any("timed out" in item.casefold() for item in rec_err.unanswered_fields)

    # Stored credential is preserved if switch_to_auth_mode('sign_in') fails from create_account
    saved_before = creds.get("priceline.wd1.myworkdayjobs.com", "alex@icloud.com")
    assert saved_before is not None

    class _NoSwitchBrowser(_FakeBrowser):
        async def switch_to_auth_mode(self, mode: Literal["sign_in", "create_account"]) -> bool:
            return False

    browser_noswitch = _NoSwitchBrowser(steps=[], auth_screens=["create_account"])
    rec_noswitch = asyncio.run(
        fill_application(
            job,
            cand,
            browser=browser_noswitch,
            llm=_FakeLLM([]),
            credentials=creds,
            email_verifier=verifier,
        )
    )
    saved_after = creds.get("priceline.wd1.myworkdayjobs.com", "alex@icloud.com")
    assert saved_after is not None and saved_after.password == saved_before.password
    assert browser_noswitch.created_accounts == []
    assert any("stored credentials exist" in item.casefold() for item in rec_noswitch.unanswered_fields)


def test_date_field_fastpath_and_sensitive_birthdate_guards() -> None:
    cand = _SAMPLE_CANDIDATE.model_copy(update={"email": "alex@icloud.com"})

    assert match_standard_field(FormField(selector="#d1", label="Today's Date", field_type="text"), cand) is not None
    assert (
        match_standard_field(FormField(selector="#d2", label="Available Start Date", field_type="date"), cand)
        is not None
    )
    assert (
        match_standard_field(FormField(selector="#d3", label="Expected Graduation Date", field_type="date"), cand)
        is None
    )
    assert _is_sensitive_field(FormField(selector="#b1", label="Birthdate", field_type="date")) is True
    assert _is_sensitive_field(FormField(selector="#b2", label="DOB", field_type="text")) is True


def test_playwright_driver_radiogroup_missing_auth_and_submit_guards() -> None:
    class _FakeRadioOption:
        def __init__(self, text: str) -> None:
            self._text = text
            self.clicked = 0

        async def inner_text(self) -> str:
            return self._text

        async def get_attribute(self, name: str) -> str | None:
            return None

        async def scroll_into_view_if_needed(self) -> None:
            return None

        async def click(self, **_: Any) -> None:
            self.clicked += 1

    class _FakeLocator:
        def __init__(
            self,
            *,
            count_val: int = 1,
            eval_val: Any = None,
            radio_items: list[_FakeRadioOption] | None = None,
        ) -> None:
            self._count = count_val
            self._eval = eval_val
            self._radios = radio_items or []
            self.pressed: list[str] = []

        @property
        def first(self) -> _FakeLocator:
            return self

        def nth(self, idx: int) -> Any:
            return self._radios[idx] if self._radios else self

        def locator(self, selector: str) -> _FakeLocator:
            return _FakeLocator(count_val=len(self._radios), radio_items=self._radios)

        async def count(self) -> int:
            return self._count

        async def evaluate(self, script: str) -> Any:
            return self._eval

        async def get_attribute(self, name: str) -> str | None:
            return None

        async def fill(self, value: str) -> None:
            return None

        async def press(self, key: str) -> None:
            self.pressed.append(key)

    class _FakePage:
        def __init__(self, *, mode: str | None = None, has_submit: bool = False, missing_email: bool = False) -> None:
            self.url = "https://example.myworkdayjobs.test/apply"
            self._mode = mode
            self._has_submit = has_submit
            self._missing_email = missing_email
            self.radios = [_FakeRadioOption("Not Applicable"), _FakeRadioOption("No")]
            self.otp_loc = _FakeLocator(count_val=1)

        def is_closed(self) -> bool:
            return False

        def locator(self, selector: str) -> _FakeLocator:
            if 'role="radio"' in selector or "role='radio'" in selector:
                return _FakeLocator(count_val=len(self.radios), radio_items=self.radios)
            if "#rg" in selector:
                return _FakeLocator(
                    eval_val=["div", "", "", "radiogroup", "", "rg", ""],
                    radio_items=self.radios,
                )
            if ("email" in selector or "main input[type='text']" in selector) and self._missing_email:
                return _FakeLocator(count_val=0)
            if "one-time-code" in selector:
                return self.otp_loc
            return _FakeLocator(count_val=1)

        async def evaluate(self, script: str, *args: Any) -> Any:
            if "submitStopRe" in script and "verifyHeadingRe" not in script and "textMap" not in script:
                return self._has_submit
            if "verifyHeadingRe" in script:
                return self._mode
            return False

        async def wait_for_timeout(self, ms: int) -> None:
            return None

    drv = PlaywrightFormDriver(headless=True)

    # 1. Two-pass radiogroup selects exact 'No' instead of substring 'Not Applicable'
    page_rg = _FakePage()
    drv.page = page_rg  # type: ignore[assignment]
    asyncio.run(drv.fill("#rg", "No"))
    assert page_rg.radios[0].clicked == 0
    assert page_rg.radios[1].clicked == 1

    # 2. Missing email input returns clean error tuple instead of timing out
    drv.page = _FakePage(mode="sign_in", missing_email=True)  # type: ignore[assignment]
    assert asyncio.run(drv.submit_sign_in("alex@icloud.com", "pw")) == (
        "error",
        "Email input not found on Sign In screen",
    )
    drv.page = _FakePage(mode="create_account", missing_email=True)  # type: ignore[assignment]
    assert asyncio.run(drv.submit_create_account("alex@icloud.com", "pw")) == (
        "error",
        "Email input not found on Create Account screen",
    )

    # 3. Verification code refuses action when a Submit button is visible & open_verification_link rejects http://
    page_submit = _FakePage(mode="email_verification", has_submit=True)
    drv.page = page_submit  # type: ignore[assignment]
    status, msg = asyncio.run(drv.submit_verification_code("123456"))
    assert status == "blocker" and "manually" in msg
    assert page_submit.otp_loc.pressed == []
    assert asyncio.run(drv.open_verification_link("http://insecure.example.test/verify")) is False

    # 4. _wait_auth_outcome returns error (never 'ok') if auth screen does not transition
    page_stuck = _FakePage(mode="email_verification")
    status_stuck, msg_stuck = asyncio.run(drv._wait_auth_outcome(page_stuck, "email_verification"))  # type: ignore[arg-type]
    assert status_stuck == "blocker" and "manually" in msg_stuck.casefold()

    # 5. Native <input type="radio"> rejects short value ('No') instead of matching 'Not Applicable'
    class _FakeNativeRadio:
        def __init__(self, radio_id: str, val: str, lbl: str) -> None:
            self._meta = [radio_id, val, lbl]
            self.checked = False

        async def evaluate(self, script: str) -> Any:
            return self._meta

        async def check(self, **_: Any) -> None:
            self.checked = True

    class _FakeNativeRadioPage(_FakePage):
        def __init__(self) -> None:
            super().__init__()
            self.native_radios = [_FakeNativeRadio("r1", "na", "Not Applicable")]

        def locator(self, selector: str) -> _FakeLocator:
            if "#native-radio" in selector:
                return _FakeLocator(eval_val=["input", "radio", "q_opt", "", "", "r1", ""])
            if "input[type='radio'][name=\"q_opt\"]" in selector:
                return _FakeLocator(count_val=len(self.native_radios), radio_items=self.native_radios)  # type: ignore[arg-type]
            return super().locator(selector)

    drv.page = _FakeNativeRadioPage()  # type: ignore[assignment]
    with pytest.raises(ValueError, match="not found for group"):
        asyncio.run(drv.fill("#native-radio", "No"))


def test_json_application_store_deduplicates_urls_and_tracks_status(tmp_path: Path) -> None:
    store = JsonApplicationStore(tmp_path / "applications.json")
    rec = ApplicationRecord(
        job_url="https://example.test/jobs/123/",
        company="Prairie Freight Co.",
        title="Operations Analyst",
        status="discovered",
    )
    store.save(rec)
    loaded = store.get_by_url("https://example.test/jobs/123")
    assert loaded is not None and loaded.status == "discovered"

    store.save(rec.model_copy(update={"status": "applied"}))
    raw_records = json.loads((tmp_path / "applications.json").read_text(encoding="utf-8"))
    assert len(raw_records) == 1
    assert store.get_by_url("https://example.test/jobs/123/").status == "applied"  # type: ignore[union-attr]


def test_playwright_driver_retries_execution_context_destroyed_during_navigation() -> None:
    class _FakeElementHandle:
        def __init__(self, on_click: Any) -> None:
            self._on_click = on_click
            self.clicked = 0

        def as_element(self) -> Any:
            return self

        async def evaluate(self, script: str) -> Any:
            return None

        async def scroll_into_view_if_needed(self) -> None:
            return None

        async def click(self) -> None:
            self.clicked += 1
            self._on_click()

    class _NullHandle:
        def as_element(self) -> None:
            return None

    class _NavigatingPage:
        def __init__(self) -> None:
            self.url = "https://example.test/job/1"
            self.nav_failures_remaining = 0
            self.form_ready = False
            self.wait_load_calls = 0

        def is_closed(self) -> bool:
            return False

        async def wait_for_load_state(self, state: str, timeout: int = 5000) -> None:
            self.wait_load_calls += 1

        async def wait_for_timeout(self, ms: int) -> None:
            return None

        def _trigger_nav(self) -> None:
            self.nav_failures_remaining = 2
            self.form_ready = True
            self.url = "https://ats.example.test/apply/1"

        async def evaluate(self, script: str, *args: Any) -> Any:
            if self.nav_failures_remaining > 0:
                self.nav_failures_remaining -= 1
                raise RuntimeError(
                    "Page.evaluate: Execution context was destroyed, most likely because of a navigation"
                )
            if "authenticator" in script.casefold():
                return None  # DETECT_BLOCKER_JS is 2FA-only now
            if "verifyHeadingRe" in script:
                return None
            if "querySelectorAll" in script and self.form_ready:
                return [
                    {
                        "selector": "#fname",
                        "label": "First Name",
                        "field_type": "text",
                        "required": True,
                        "options": [],
                        "current_value": "",
                    },
                    {
                        "selector": "#email",
                        "label": "Email",
                        "field_type": "text",
                        "required": True,
                        "options": [],
                        "current_value": "",
                    },
                ]
            return []

        async def evaluate_handle(self, script: str, *args: Any) -> Any:
            if not self.form_ready:
                return _FakeElementHandle(self._trigger_nav)
            return _NullHandle()

    drv = PlaywrightFormDriver(headless=True)
    page = _NavigatingPage()
    drv.page = page  # type: ignore[assignment]

    entered = asyncio.run(drv.enter_application_form(prefer_autofill=True))
    assert entered is True
    assert page.nav_failures_remaining == 0
    assert page.wait_load_calls >= 2

    # Non-navigation errors still propagate immediately without retrying
    class _BrokenPage(_NavigatingPage):
        async def evaluate(self, script: str, *args: Any) -> Any:
            raise RuntimeError("SyntaxError: unexpected token")

    drv.page = _BrokenPage()  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="unexpected token"):
        asyncio.run(drv.detect_blocker())


def test_form_filler_provider_neutral_messages_and_account_email_override(tmp_path: Path) -> None:
    job_url = "https://example.myworkdayjobs.test/en-US/Jobs/job/Toronto/Analyst_R10"
    job = Job(title="Operations Analyst", company="Prairie Freight Co.", job_url=job_url)
    creds = _temp_credential_vault(tmp_path)

    # 1. account_email_override takes precedence over unsupported candidate.email and accepts dict[str, Any] baselines
    cand_outlook = _SAMPLE_CANDIDATE.model_copy(update={"email": "alex@outlook.com"})
    gmail_verifier = _FakeEmailVerifier(
        EmailVerification(uid=7, subject="Verify", code="998877"),
        email="fallback@gmail.com",
        provider="gmail-mcp",
        baseline_state={"seen_ids": ["msg-1"]},
    )
    browser_ok = _FakeBrowser(
        steps=[[FormField(selector="#fname", label="First Name*", field_type="text", required=True)]],
        auth_screens=["create_account", "email_verification"],
    )
    rec_ok = asyncio.run(
        fill_application(
            job,
            cand_outlook,
            browser=browser_ok,
            llm=_FakeLLM([]),
            credentials=creds,
            email_verifier=gmail_verifier,
            account_email_override="alex@gmail.com",
        )
    )
    assert "Email verification required" in rec_ok.unanswered_fields[0]
    assert len(browser_ok.created_accounts) == 1
    assert browser_ok.created_accounts[0][0] == "alex@gmail.com"
    assert browser_ok.submitted_codes == []
    assert gmail_verifier.wait_calls == []
    saved = creds.get("example.myworkdayjobs.test", "alex@gmail.com")
    assert saved is not None and saved.verified is False

    # 2. Timeout and exception errors surface active provider_name() instead of hardcoded 'icloud-mcp'
    browser_timeout = _FakeBrowser(steps=[], auth_screens=["create_account", "email_verification"])
    timeout_verifier = _FakeEmailVerifier(None, email="alex@gmail.com", provider="gmail-mcp")
    rec_timeout = asyncio.run(
        fill_application(
            job,
            cand_outlook,
            browser=browser_timeout,
            llm=_FakeLLM([]),
            email_verifier=timeout_verifier,
            account_email_override="alex@gmail.com",
        )
    )
    assert any("verification required" in msg.casefold() for msg in rec_timeout.unanswered_fields)

    browser_err = _FakeBrowser(steps=[], auth_screens=["create_account", "email_verification"])
    err_verifier = _FakeEmailVerifier(
        None,
        email="alex@gmail.com",
        provider="gmail-mcp",
        wait_error=RuntimeError("OAuth expired"),
    )
    rec_err = asyncio.run(
        fill_application(
            job,
            cand_outlook,
            browser=browser_err,
            llm=_FakeLLM([]),
            email_verifier=err_verifier,
            account_email_override="alex@gmail.com",
        )
    )
    assert any("verification required" in msg.casefold() for msg in rec_err.unanswered_fields)
    assert all("icloud-mcp" not in msg for msg in rec_err.unanswered_fields)

    # 3. Missing candidate email uses neutral message (never mentioning ICLOUD_USERNAME)
    cand_no_email = _SAMPLE_CANDIDATE.model_copy(update={"email": None})
    browser_no_email = _FakeBrowser(steps=[], auth_screens=["create_account"])
    rec_no_email = asyncio.run(fill_application(job, cand_no_email, browser=browser_no_email, llm=_FakeLLM([])))
    assert len(rec_no_email.unanswered_fields) == 1
    assert "email mcp" in rec_no_email.unanswered_fields[0].casefold()
    assert "ICLOUD_USERNAME" not in rec_no_email.unanswered_fields[0]


def test_gmail_mcp_verification_reader_read_only_and_parsing() -> None:
    fake_gmail = FastMCP("gmail")
    search_calls: list[tuple[str, int]] = []
    read_calls: list[str] = []
    poll_state = {"count": 0}

    @fake_gmail.tool()
    def search_emails(query: str, maxResults: int = 20) -> str:
        search_calls.append((query, maxResults))
        if query == "in:inbox":
            return (
                "ID: seen-1\n"
                "Subject: Verify your Workday account\n"
                "From: Priceline Careers <noreply@myworkday.com>\n"
                "Date: Wed, 26 Nov 2026 13:00:00 -0500"
            )
        poll_state["count"] += 1
        if poll_state["count"] == 1:
            return "No emails found."
        return (
            "ID: seen-1\n"
            "Subject: Verify your Workday account\n"
            "From: Priceline Careers <noreply@myworkday.com>\n"
            "Date: Wed, 26 Nov 2026 13:00:00 -0500\n\n"
            "ID: noise-1\n"
            "Subject: Weekly Job Digest\n"
            "From: newsletter@example.com\n"
            "Date: Wed, 26 Nov 2026 13:05:00 -0500\n\n"
            "ID: ver-2\n"
            "Subject: Please confirm your email: Priceline\n"
            "From: Priceline Careers <noreply@myworkday.com>\n"
            "Date: Wed, 26 Nov 2026 13:06:00 -0500"
        )

    @fake_gmail.tool()
    def read_email(messageId: str) -> str:
        read_calls.append(messageId)
        if messageId == "ver-2":
            return (
                "Thread ID: thr-2\n"
                "Subject: Please confirm your email: Priceline\n"
                "From: Priceline Careers <noreply@myworkday.com>\n"
                "To: alex@gmail.com\n"
                "Date: Wed, 26 Nov 2026 13:06:00 -0500\n\n"
                "<html><body>"
                "<p>Use verification code: <strong>749201</strong> or "
                '<a href="https://priceline.wd1.myworkdayjobs.com/en-US/Jobs/userVerify?t=tok1&amp;src=mail">'
                "Confirm Account</a>.</p>"
                "</body></html>\n\n"
                "Attachments (1):\n"
                "- logo.png (image/png, 4 KB, ID: 999888)"
            )
        return ""

    @asynccontextmanager
    async def session_factory() -> Any:
        async with FastMCPClient(fake_gmail) as client:
            yield client

    reader = GmailMcpVerificationReader(email="alex@gmail.com", session_factory=session_factory)
    assert reader.provider_name() == "gmail-mcp"
    assert reader.account_email() == "alex@gmail.com"
    assert GmailMcpVerificationReader.ALLOWED_TOOLS == frozenset({"search_emails", "read_email"})

    baseline = asyncio.run(reader.snapshot_inbox_state())
    assert isinstance(baseline["after_epoch"], int) and baseline["after_epoch"] > 0
    assert baseline["seen_ids"] == ["seen-1"]
    assert search_calls[0] == ("in:inbox", 20)

    result = asyncio.run(
        reader.wait_for_verification(
            baseline_uids=baseline,
            site_key="priceline.wd1.myworkdayjobs.com",
            company="Priceline",
            timeout_seconds=1.0,
            poll_interval=0.0,
        )
    )
    assert result is not None
    assert result.code == "749201"
    assert result.verification_url == "https://priceline.wd1.myworkdayjobs.com/en-US/Jobs/userVerify?t=tok1&src=mail"
    assert read_calls == ["ver-2"]
    assert search_calls[1] == (f"in:inbox after:{baseline['after_epoch']}", 20)

    # Verify strict read-only tool allowlist blocks mutating Gmail MCP tools before session dispatch
    class _SpySession:
        def __init__(self) -> None:
            self.called = False

        async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
            self.called = True
            return None

    spy = _SpySession()
    for blocked in ("send_email", "draft_email", "modify_email", "delete_email"):
        with pytest.raises(PermissionError):
            asyncio.run(reader._call_tool(spy, blocked, {"messageId": "ver-2"}))
        assert spy.called is False

    # Verify parser helpers on plain-text & single-line header shorthand + Attachments footer stripping
    parsed_list = parse_gmail_search_results("No emails found.")
    assert parsed_list == []
    parsed_read = parse_gmail_read_result(
        "Thread ID: t1 / Subject: Code / From: a@b.com / To: u@gmail.com / Date: Today\n\n"
        "Code: 551199\n\nAttachments (2):\n- a.pdf (ID: 112233)"
    )
    assert parsed_read == {"subject": "Code", "from": "a@b.com", "body": "Code: 551199"}

    # Verify `@gongrzhe/server-gmail-autoauth-mcp` "Error: ..." text replies without isError=True raise RuntimeError
    err_gmail = FastMCP("gmail-err")

    @err_gmail.tool(name="search_emails")
    def _err_search_emails(query: str, maxResults: int = 20) -> str:
        if "after:" in query:
            return (
                "ID: bad-1\n"
                "Subject: Verify your account\n"
                "From: Careers <noreply@myworkday.com>\n"
                "Date: Wed, 26 Nov 2026 13:06:00 -0500"
            )
        return "Error: invalid_grant"

    @err_gmail.tool(name="read_email")
    def _err_read_email(messageId: str) -> str:
        return "Error: token expired"

    @asynccontextmanager
    async def err_session_factory() -> Any:
        async with FastMCPClient(err_gmail) as client:
            yield client

    err_reader = GmailMcpVerificationReader(email="alex@gmail.com", session_factory=err_session_factory)
    with pytest.raises(RuntimeError, match="Error: invalid_grant"):
        asyncio.run(err_reader.snapshot_inbox_state())
    with pytest.raises(RuntimeError, match="Error: token expired"):
        asyncio.run(
            err_reader.wait_for_verification(
                baseline_uids={"after_epoch": 1700000000, "seen_ids": []},
                site_key="priceline.wd1.myworkdayjobs.com",
                timeout_seconds=0.1,
            )
        )


def test_gmail_command_expansion_and_server_params(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GMAIL_MCP_COMMAND", raising=False)
    monkeypatch.delenv("GMAIL_OAUTH_PATH", raising=False)
    monkeypatch.delenv("GMAIL_CREDENTIALS_PATH", raising=False)

    monkeypatch.setattr(
        "infrastructure.gmail_mcp_client.shutil.which",
        lambda cmd: "/usr/local/bin/npx" if cmd == "npx" else None,
    )
    cmd, args = resolve_gmail_mcp_command()
    assert cmd == "/usr/local/bin/npx"
    assert args == ["-y", "@gongrzhe/server-gmail-autoauth-mcp"]

    local_bin = tmp_path / ".local" / "bin" / "gmail-mcp"
    local_bin.parent.mkdir(parents=True)
    local_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    assert resolve_gmail_mcp_command() == (str(local_bin), [])

    monkeypatch.setenv("GMAIL_MCP_COMMAND", "~/bin/gmail-mcp --stdio")
    monkeypatch.setenv("GMAIL_OAUTH_PATH", "~/secrets/gcp-oauth.keys.json")
    monkeypatch.setenv("GMAIL_CREDENTIALS_PATH", "~/secrets/credentials.json")
    cmd2, args2 = resolve_gmail_mcp_command()
    assert cmd2 == str(tmp_path / "bin" / "gmail-mcp")
    assert args2 == ["--stdio"]

    reader = GmailMcpVerificationReader(email="alex@gmail.com")
    params = reader.build_server_params()
    assert params.command == str(tmp_path / "bin" / "gmail-mcp")
    assert params.args == ["--stdio"]
    assert params.env is not None
    assert params.env["GMAIL_OAUTH_PATH"] == str(tmp_path / "secrets" / "gcp-oauth.keys.json")
    assert params.env["GMAIL_CREDENTIALS_PATH"] == str(tmp_path / "secrets" / "credentials.json")

    monkeypatch.delenv("GMAIL_MCP_COMMAND", raising=False)
    local_bin.unlink()
    monkeypatch.setattr("infrastructure.gmail_mcp_client.shutil.which", lambda _: None)
    with pytest.raises(RuntimeError, match="Gmail MCP launcher"):
        resolve_gmail_mcp_command()


def test_local_email_mcp_provisioner_and_setup_helpers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class _FakeKeyring:
        def __init__(self) -> None:
            self.items: dict[tuple[str, str], str] = {}

        def get_password(self, service: str, username: str) -> str | None:
            return self.items.get((service, username))

        def set_password(self, service: str, username: str, password: str) -> None:
            self.items[(service, username)] = password

    fake_keyring = _FakeKeyring()
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ICLOUD_MCP_COMMAND", "icloud-mcp")
    monkeypatch.setenv("GMAIL_MCP_COMMAND", "npx -y @gongrzhe/server-gmail-autoauth-mcp")
    monkeypatch.delenv("ICLOUD_APP_PASSWORD", raising=False)
    monkeypatch.delenv("ICLOUD_KEYRING_SERVICE", raising=False)
    monkeypatch.delenv("GMAIL_OAUTH_PATH", raising=False)
    monkeypatch.delenv("GMAIL_CREDENTIALS_PATH", raising=False)

    provisioner = LocalEmailMcpProvisioner(keyring_backend=fake_keyring)

    # 1. Unsupported and empty emails
    for bad_email in (None, "", "alex@outlook.com"):
        st = provisioner.inspect(bad_email)
        assert st.provider == "unsupported"
        assert st.ready is False
        assert st.missing == ["supported_email"]
        assert st.config is None
        assert any("Gmail" in line and "iCloud" in line for line in st.instructions)

    # 2. iCloud readiness -> store password in Keychain -> ready without secret leakage
    ic_missing = provisioner.inspect("alex@icloud.com")
    assert ic_missing.provider == "icloud"
    assert ic_missing.ready is False
    assert ic_missing.missing == ["icloud_app_password"]

    app_secret = "abcd-efgh-ijkl-mnop"
    store_icloud_password("icloud-mcp", "alex@icloud.com", app_secret, keyring_backend=fake_keyring)
    assert fake_keyring.get_password("icloud-mcp", "alex@icloud.com") == app_secret

    ic_ready = provisioner.inspect("Alex <alex@icloud.com>")
    assert ic_ready.provider == "icloud"
    assert ic_ready.ready is True
    assert ic_ready.missing == []
    assert ic_ready.config == EmailMcpConfig(
        provider="icloud",
        email="alex@icloud.com",
        icloud_keyring_service="icloud-mcp",
    )
    assert app_secret not in json.dumps(ic_ready.model_dump())

    ic_reader = provisioner.build_reader(ic_ready.config)
    assert ic_reader.provider_name() == "icloud-mcp"
    assert ic_reader.account_email() == "alex@icloud.com"

    # 3. Gmail missing keys/token -> stage OAuth JSON (0o600) -> run auth flow (0o600) -> ready
    gm_missing_both = provisioner.inspect("alex@gmail.com")
    assert gm_missing_both.provider == "gmail"
    assert gm_missing_both.ready is False
    assert gm_missing_both.missing == ["gmail_oauth_keys", "gmail_oauth_token"]

    bad_json = tmp_path / "bad.json"
    bad_json.write_text('{"other": 1}', encoding="utf-8")
    with pytest.raises(ValueError, match="installed"):
        stage_gmail_oauth_keys(bad_json)

    src_oauth = tmp_path / "downloads" / "client_secret.json"
    src_oauth.parent.mkdir(parents=True)
    client_secret = "super-client-secret-value"
    src_oauth.write_text(
        json.dumps({"installed": {"client_id": "cid-1", "client_secret": client_secret}}),
        encoding="utf-8",
    )
    staged_oauth = stage_gmail_oauth_keys(src_oauth)
    assert staged_oauth == tmp_path / ".gmail-mcp" / "gcp-oauth.keys.json"
    assert stat.S_IMODE(staged_oauth.stat().st_mode) == 0o600
    assert stat.S_IMODE(staged_oauth.parent.stat().st_mode) == 0o700

    gm_missing_tok = provisioner.inspect("alex@gmail.com")
    assert gm_missing_tok.ready is False
    assert gm_missing_tok.missing == ["gmail_oauth_token"]

    refresh_secret = "super-refresh-token-value"
    seen_runs: list[tuple[list[str], dict[str, str]]] = []

    def fake_runner(cmd: list[str], *, env: dict[str, str], check: bool = False, timeout: float | None = None) -> Any:
        seen_runs.append((cmd, env))
        Path(env["GMAIL_CREDENTIALS_PATH"]).write_text(
            json.dumps({"refresh_token": refresh_secret}),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0)

    creds_file = run_gmail_oauth_flow(staged_oauth, runner=fake_runner)
    assert creds_file == tmp_path / ".gmail-mcp" / "credentials.json"
    assert stat.S_IMODE(creds_file.stat().st_mode) == 0o600
    assert seen_runs[0][0] == ["npx", "-y", "@gongrzhe/server-gmail-autoauth-mcp", "auth"]
    assert seen_runs[0][1]["GMAIL_OAUTH_PATH"] == str(staged_oauth)
    assert seen_runs[0][1]["GMAIL_CREDENTIALS_PATH"] == str(creds_file)

    gm_ready = provisioner.inspect("alex@gmail.com")
    assert gm_ready.provider == "gmail"
    assert gm_ready.ready is True
    assert gm_ready.config == EmailMcpConfig(
        provider="gmail",
        email="alex@gmail.com",
        gmail_oauth_path=str(staged_oauth),
        gmail_credentials_path=str(creds_file),
    )
    serialized = json.dumps(gm_ready.model_dump())
    assert client_secret not in serialized
    assert refresh_secret not in serialized

    gm_reader = provisioner.build_reader(gm_ready.config)
    assert gm_reader.provider_name() == "gmail-mcp"
    assert gm_reader.account_email() == "alex@gmail.com"

    # 4. Override switches provider from unsupported résumé email & catches provider/domain mismatch
    ov_ok = provisioner.inspect("alex@outlook.com", override=EmailMcpConfig(provider="gmail", email="alex@gmail.com"))
    assert ov_ok.ready is True and ov_ok.config is not None and ov_ok.config.provider == "gmail"

    ov_mismatch = provisioner.inspect(
        "alex@outlook.com",
        override=EmailMcpConfig(provider="gmail", email="alex@icloud.com"),
    )
    assert ov_mismatch.ready is False
    assert ov_mismatch.missing == ["supported_email"]

    captured = capsys.readouterr()
    assert app_secret not in captured.out + captured.err
    assert client_secret not in captured.out + captured.err
    assert refresh_secret not in captured.out + captured.err




@pytest.mark.browser
def test_dropzone_file_upload_labeling_selectors_and_attachment(tmp_path: Path) -> None:
    from playwright.async_api import async_playwright

    cand = _SAMPLE_CANDIDATE.model_copy(update={"email": "alex@example.test"})
    dropzone_field = FormField(
        selector='input[type="file"] >> nth=0',
        label="Drop or select (.doc / .docx / .pdf)",
        field_type="file",
        required=False,
    )
    matched_first = match_standard_field(dropzone_field, cand, resume_pdf="/tmp/resume.pdf", allow_generic_resume=True)
    assert matched_first is not None and matched_first.value == "/tmp/resume.pdf"
    matched_second = match_standard_field(
        dropzone_field, cand, resume_pdf="/tmp/resume.pdf", allow_generic_resume=False
    )
    assert matched_second is not None and matched_second.value is None

    resume_pdf = tmp_path / "alex_resume.pdf"
    cover_pdf = tmp_path / "alex_cover_letter.pdf"
    resume_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    cover_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    html = """
    <html><body><form>
      <div data-testid="field">
        <span>Résumé*</span>
        <div>
          <label data-testid="resume" style="display:flex;width:300px;height:60px;">
            Drop or select (.doc / .docx / .pdf)
            <input type="file" data-testid="input-resume" accept=".doc,.docx,.pdf" style="display:none" />
          </label>
        </div>
      </div>
      <div data-testid="field">
        <span>Cover letter</span>
        <div>
          <label data-testid="cover_letter" style="display:flex;width:300px;height:60px;">
            Drop or select (.doc / .docx / .pdf)
            <input type="file" data-testid="input-cover_letter" accept=".doc,.docx,.pdf" style="display:none" />
          </label>
        </div>
      </div>
      <div class="field-no-testid">
        <span>Cover Letter (Optional)</span>
        <label style="display:flex;width:300px;height:60px;">
          Drag and drop (.pdf)
          <input type="file" accept=".pdf" style="display:none" />
        </label>
      </div>
      <div class="field-extra">
        <span>Additional Supporting Document</span>
        <label style="display:flex;width:300px;height:60px;">
          Drop or select (.pdf)
          <input type="file" accept=".pdf" style="display:none" />
        </label>
      </div>
    </form></body></html>
    """

    async def _run() -> None:
        async with async_playwright() as pw:
            browser = await _launch_headless_chromium(pw)
            page = await browser.new_page()
            await page.set_content(html)

            drv = PlaywrightFormDriver(headless=True, upload_roots=(tmp_path,))
            drv.page = page

            fields = await drv.extract_fields()
            assert [(f.selector, f.label) for f in fields] == [
                ('input[type="file"][data-testid="input-resume"]', "Resume"),
                ('input[type="file"][data-testid="input-cover_letter"]', "Cover Letter"),
                ('input[type="file"] >> nth=2', "Cover Letter"),
                ('input[type="file"] >> nth=3', "Drop or select (.pdf)"),
            ]

            resume_ans = match_standard_field(fields[0], cand, resume_pdf=resume_pdf, cover_letter_pdf=cover_pdf)
            cover_ans = match_standard_field(fields[1], cand, resume_pdf=resume_pdf, cover_letter_pdf=cover_pdf)
            extra_ans = match_standard_field(
                fields[3], cand, resume_pdf=resume_pdf, cover_letter_pdf=cover_pdf, allow_generic_resume=False
            )
            assert resume_ans is not None and resume_ans.value == str(resume_pdf)
            assert cover_ans is not None and cover_ans.value == str(cover_pdf)
            assert extra_ans is not None and extra_ans.value is None

            await drv.upload(fields[0].selector, resume_ans.value)
            await drv.upload(fields[1].selector, cover_ans.value)
            attached = await page.evaluate(
                """() => Array.from(document.querySelectorAll('input[type="file"]')).map(
                    el => Array.from(el.files || []).map(f => f.name)
                )"""
            )
            assert attached == [["alex_resume.pdf"], ["alex_cover_letter.pdf"], [], []]
            await browser.close()

    asyncio.run(_run())




@pytest.mark.browser
def test_playwright_radio_extraction_filling_and_terminal_question_escalation() -> None:
    from playwright.async_api import async_playwright

    from infrastructure.playwright_driver import PlaywrightFormDriver

    cand = _SAMPLE_CANDIDATE.model_copy(update={"email": "alex@example.test"})
    job = Job(title="Operations Analyst", company="Prairie Freight Co.", job_url="https://example.test/apply")

    html = """
    <html><body><form>
      <div class="field">
        <p class="question">Are you legally authorized to work in Canada? *</p>
        <div class="radio-row">
          <input type="radio" id="wa-yes" name="work_auth" value="yes" />
          <label for="wa-yes">Yes</label>
        </div>
        <div class="radio-row">
          <input type="radio" id="wa-no" name="work_auth" value="no" />
          <label for="wa-no">No</label>
        </div>
      </div>
      <div class="field">
        <div id="reloc-q">Are you willing to relocate to Calgary?</div>
        <div id="rg-reloc" role="radiogroup" aria-labelledby="reloc-q">
          <div role="radio" aria-checked="false" onclick="this.setAttribute('aria-checked','true')">
            <span class="radio-label">Yes</span>
          </div>
          <div role="radio" aria-checked="false" onclick="this.setAttribute('aria-checked','true')">
            <span class="radio-label">No</span>
          </div>
        </div>
      </div>
      <div class="field">
        <div id="hybrid-q">Can you work hybrid 3 days per week?</div>
        <span id="opt-yes-lbl" style="display:none">Yes</span>
        <span id="opt-no-lbl" style="display:none">No</span>
        <div id="rg-hybrid" role="radiogroup" aria-labelledby="hybrid-q">
          <div role="radio" aria-checked="false" aria-labelledby="opt-yes-lbl"
               style="width:20px;height:20px"
               onclick="this.setAttribute('aria-checked','true')">
            <input type="radio" style="display:none" />
          </div>
          <div role="radio" aria-checked="false" aria-labelledby="opt-no-lbl"
               style="width:20px;height:20px"
               onclick="this.setAttribute('aria-checked','true')">
            <input type="radio" style="display:none" />
          </div>
        </div>
      </div>
      <div class="field">
        <div class="question">Do you have hands-on SQL experience?</div>
        <input type="radio" name="q_sql" value="1" aria-label="Yes" />
        <input type="radio" name="q_sql" value="0" aria-label="No" />
      </div>
    </form></body></html>
    """

    async def _run() -> None:
        async with async_playwright() as pw:
            browser = await _launch_headless_chromium(pw)
            page = await browser.new_page()
            await page.route(
                job.job_url,
                lambda route: route.fulfill(status=200, content_type="text/html", body=html),
            )
            await page.goto(job.job_url, wait_until="domcontentloaded")

            drv = PlaywrightFormDriver(headless=True)
            drv.page = page

            fields = await drv.extract_fields()
            assert [(f.label, f.field_type, f.options, f.required) for f in fields] == [
                ("Are you legally authorized to work in Canada? *", "radio", ["Yes", "No"], True),
                ("Do you have hands-on SQL experience?", "radio", ["Yes", "No"], False),
                ("Are you willing to relocate to Calgary?", "radio", ["Yes", "No"], False),
                ("Can you work hybrid 3 days per week?", "radio", ["Yes", "No"], False),
            ]

            llm = _FakeLLM(
                [
                    FormFillPlan(
                        answers=[
                            FieldAnswer(selector="#wa-yes", value="Yes", needs_human=False),
                            FieldAnswer(selector="input[name='q_sql']", value="Yes", needs_human=False),
                            FieldAnswer(selector="#rg-hybrid", value=False, needs_human=False),
                        ]
                    )
                ]
            )
            record = await fill_application(job, cand, browser=drv, llm=llm, resume_current_page=True)
            assert record.unanswered_fields == [
                "Are you legally authorized to work in Canada? *",
                "Are you willing to relocate to Calgary?",
            ]
            dom_state = await page.evaluate(
                """() => ({
                    workAuthChecked: (
                        document.getElementById('wa-yes').checked || document.getElementById('wa-no').checked
                    ),
                    sqlYesChecked: document.querySelector('input[name="q_sql"][value="1"]').checked,
                    hybridNoChecked: (
                        document.querySelectorAll('#rg-hybrid [role="radio"]')[1].getAttribute('aria-checked')
                    ),
                })"""
            )
            assert dom_state == {"workAuthChecked": False, "sqlYesChecked": True, "hybridNoChecked": "true"}
            await browser.close()

    asyncio.run(_run())


def test_phase2_form_filler_jd_max_salary_relative_radio_and_eligibility_blocker() -> None:
    from application.form_filler import fill_application_outcome
    from domain.candidate import CandidateDemographics, WorkAuthorization

    cand = _SAMPLE_CANDIDATE.model_copy(
        update={
            "email": "alex@example.test",
            "location": Location(city="Toronto", province="ON", country_code="CA"),
            "work_authorizations": [WorkAuthorization(country_code="CA", authorized=True, sponsorship_required=False)],
            "demographics": CandidateDemographics(gender="Prefer not to say"),
        }
    )
    job = Job(
        title="Data Consultant",
        company="Ernst & Young LLP",
        location=Location(city="Toronto", province="ON", country_code="CA"),
        job_url="https://example.test/ey-apply",
    )

    step0 = [
        FormField(selector="#sal", label="Desired Annual Salary", field_type="text", required=True),
        FormField(
            selector="#rel",
            label="Do you have any relatives currently working at Ernst & Young?",
            field_type="radio",
            options=["Yes", "No"],
            required=True,
        ),
        FormField(
            selector="#cpa",
            label="Do you hold an active CPA license?",
            field_type="radio",
            options=["Yes", "No"],
            required=True,
        ),
    ]
    step1 = [FormField(selector="#extra", label="Extra Step", field_type="text")]
    browser = _FakeBrowser(
        steps=[step0, step1],
        posting={"description": "Compensation range for this Toronto role is $120k-$155k CAD annually."},
    )
    llm = _FakeLLM(
        [
            FormFillPlan(
                answers=[
                    FieldAnswer(selector="#rel", value="No", needs_human=False),
                    FieldAnswer(
                        selector="#cpa",
                        value=None,
                        needs_human=True,
                        blocks_eligibility=True,
                        reason="Active CPA license required.",
                    ),
                ],
                blocks_application_eligibility=True,
                eligibility_summary="Requires active CPA license.",
            )
        ]
    )
    outcome = asyncio.run(fill_application_outcome(job, cand, browser=browser, llm=llm))
    assert browser.opened == ["https://example.test/ey-apply"]
    assert browser.filled == {"#rel": "No"}
    assert any("salary" in item.casefold() for item in outcome.record.unanswered_fields)
    assert "#cpa" not in browser.filled
    assert browser.advanced_steps == 0
    assert outcome.pending_profile_prompts == []
    assert any("CPA" in b for b in outcome.record.eligibility_blockers)


def test_phase3_browser_mcp_server_5tool_allowlist_and_driver(tmp_path: Path) -> None:
    from infrastructure.mcp_browser_server import (
        ALLOWED_TOOLS,
        McpBrowserFormDriver,
        create_browser_mcp_server,
    )

    fields = [
        FormField(selector="#fname", label="First Name", field_type="text", required=True),
        FormField(selector="#resume", label="Resume", field_type="file", required=True),
    ]
    inner = _FakeBrowser(steps=[fields], final_submit_steps={0})
    server = create_browser_mcp_server(inner, upload_roots=(tmp_path,))

    async def _check_tools() -> None:
        async with FastMCPClient(server) as client:
            tools = await client.list_tools()
            names = {t.name for t in tools}
            assert names == ALLOWED_TOOLS
            assert "submit_application" not in names
            assert "click_any_selector" not in names
            assert "evaluate_arbitrary_js" not in names
            for t in tools:
                desc = (t.description or "").strip()
                assert desc and "\n" not in desc

    asyncio.run(_check_tools())

    driver = McpBrowserFormDriver(inner, server=server)
    asyncio.run(driver.open("https://example.test/jobs/1"))
    extracted = asyncio.run(driver.extract_fields())
    asyncio.run(driver.fill("#fname", "Alex"))
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    asyncio.run(driver.upload("#resume", pdf))
    assert asyncio.run(driver.has_final_submit()) is True
    asyncio.run(driver.close())

    assert inner.opened == ["https://example.test/jobs/1"]
    assert [f.selector for f in extracted] == ["#fname", "#resume"]
    assert inner.filled == {"#fname": "Alex"}
    assert inner.uploaded == {"#resume": str(pdf)}

    with pytest.raises(PermissionError):
        asyncio.run(driver._call_tool("submit_application", {}))


def test_phase3_playwright_driver_listbox_hydration_and_escape_cleanup() -> None:
    class _FakeKeyboard:
        def __init__(self) -> None:
            self.pressed: list[str] = []

        async def press(self, key: str) -> None:
            self.pressed.append(key)

    class _FakeListboxLocator:
        def __init__(self, *, haspopup: str = "", visible_wait_ok: bool = True) -> None:
            self._haspopup = haspopup
            self._visible_wait_ok = visible_wait_ok
            self.clicked = 0

        @property
        def first(self) -> _FakeListboxLocator:
            return self

        async def count(self) -> int:
            return 1

        async def get_attribute(self, name: str) -> str | None:
            return self._haspopup if name == "aria-haspopup" else None

        async def scroll_into_view_if_needed(self) -> None:
            return None

        async def click(self) -> None:
            self.clicked += 1

        async def wait_for(self, *, state: str = "visible", timeout: int = 1500) -> None:
            assert timeout <= 1500
            if not self._visible_wait_ok:
                raise TimeoutError("Listbox did not open")

    class _FakeHydrationPage:
        def __init__(self) -> None:
            self.url = "https://example.myworkdayjobs.test/apply"
            self.keyboard = _FakeKeyboard()
            self.trigger = _FakeListboxLocator(haspopup="listbox")
            self.options_loc = _FakeListboxLocator(visible_wait_ok=True)
            self.eval_args: list[Any] = []

        def is_closed(self) -> bool:
            return False

        def locator(self, selector: str) -> _FakeListboxLocator:
            if selector == "#prov-btn":
                return self.trigger
            return self.options_loc

        async def evaluate(self, script: str, *args: Any) -> Any:
            if args:
                self.eval_args.append(args[0])
                return ["Ontario", "British Columbia", "Alberta"]
            return [
                {
                    "selector": "#prov-btn",
                    "label": "Province*",
                    "field_type": "select",
                    "options": [],
                    "required": True,
                    "current_value": "Select One",
                }
            ]

    page = _FakeHydrationPage()
    drv = PlaywrightFormDriver(headless=True)
    drv.page = page  # type: ignore[assignment]

    fields = asyncio.run(drv.extract_fields())
    assert len(fields) == 1
    assert fields[0].options == ["Ontario", "British Columbia", "Alberta"]
    assert page.trigger.clicked == 1
    assert page.keyboard.pressed == ["Escape"]
    assert page.eval_args == [50]


def test_form_field_and_application_fill_extensions_round_trip() -> None:
    default_field = FormField(selector="#skills", label="Skills", field_type="text")
    assert default_field.placeholder == ""
    assert default_field.section == ""
    assert default_field.frame_selector == ""
    assert default_field.is_multi_select is False

    populated_field = FormField(
        selector="#skills",
        label="Skills",
        field_type="text",
        placeholder="Type a skill",
        section="work_experience_0",
        frame_selector="iframe[name='ats-frame']",
        is_multi_select=True,
    )
    field_round_trip = FormField.model_validate(populated_field.model_dump())
    assert field_round_trip == populated_field
    assert field_round_trip.section == "work_experience_0"
    assert field_round_trip.frame_selector == "iframe[name='ats-frame']"
    assert field_round_trip.is_multi_select is True
    assert field_round_trip.placeholder == "Type a skill"

    default_record = ApplicationRecord(
        job_url="https://example.test/jobs/1",
        company="NorthStar Logistics",
        title="Operations Analyst",
    )
    assert default_record.validation_errors == []

    default_outcome = FormFillOutcome(record=default_record)
    assert default_outcome.validation_errors == []

    populated_record = default_record.model_copy(
        update={"validation_errors": ["Phone number is required", "Start date must be MM/YYYY"]}
    )
    populated_outcome = FormFillOutcome(
        record=populated_record,
        validation_errors=["Phone number is required", "Start date must be MM/YYYY"],
    )
    assert ApplicationRecord.model_validate(populated_record.model_dump()) == populated_record
    assert FormFillOutcome.model_validate(populated_outcome.model_dump()) == populated_outcome


def test_max_job_chars_context_cap_is_12000() -> None:
    assert MAX_JOB_CHARS == 12_000
    oversized_jd = "A" * 20_000
    truncated = oversized_jd[:MAX_JOB_CHARS]
    assert len(truncated) == 12_000


def test_address_apartment_street_number_and_postal_extraction_and_filling() -> None:
    from application.examples import RESUME_EXTRACTION_EXAMPLES

    # 1. Domain Location supports apartment/unit alongside street_number, street_name, and postal_code
    loc = Location(
        street_number=742,
        street_name="Maple Ave",
        apartment="Apt 4B",
        city="Calgary",
        province="AB",
        country_code="CA",
        postal_code="T2P 1J9",
    )
    assert loc.apartment == "Apt 4B"
    assert loc.street_address == "742 Maple Ave"

    # 2. RESUME_EXTRACTION_PROMPT and few-shot example explicitly teach extracting street, apartment, and postal_code
    for field_name in ("street_number", "street_name", "apartment", "postal_code"):
        assert field_name in RESUME_EXTRACTION_PROMPT.prefix
    sample_out = json.loads(RESUME_EXTRACTION_EXAMPLES[0]["output"])
    assert sample_out["location"]["street_number"] is not None
    assert sample_out["location"]["street_name"]
    assert sample_out["location"]["apartment"]
    assert sample_out["location"]["postal_code"]

    # 3. Deterministic 0-token form filling covers street number, street name, apartment/line 2, and postal/postcode
    cand = _SAMPLE_CANDIDATE.model_copy(update={"location": loc})
    job = Job(title="Operations Analyst", company="Prairie Freight Co.", job_url="https://example.test/apply-apt")
    fields = [
        FormField(selector="#st-num", label="Street Number*", field_type="text", required=True),
        FormField(selector="#st-name", label="Street Name*", field_type="text", required=True),
        FormField(selector="#addr1", label="Street Address*", field_type="text", required=True),
        FormField(selector="#apt", label="Apartment / Suite / Unit", field_type="text", required=False),
        FormField(selector="#addr2", label="Address Line 2", field_type="text", required=False),
        FormField(selector="#postcode", label="Postcode*", field_type="text", required=True),
        FormField(selector="#postal", label="Postal Code*", field_type="text", required=True),
    ]
    browser = _FakeBrowser(steps=[fields])
    llm = _FakeLLM([])
    rec = asyncio.run(fill_application(job, cand, browser=browser, llm=llm))
    assert llm.calls == []
    assert browser.filled == {
        "#st-num": "742",
        "#st-name": "Maple Ave",
        "#addr1": "742 Maple Ave",
        "#apt": "Apt 4B",
        "#addr2": "Apt 4B",
        "#postcode": "T2P 1J9",
        "#postal": "T2P 1J9",
    }
    assert rec.unanswered_fields == []

    # When absent from résumé: optional apartment skips at 0 tokens; required street number / postcode escalate
    cand_empty = _SAMPLE_CANDIDATE.model_copy(
        update={"location": Location(city="Calgary", province="AB", country_code="CA")}
    )
    missing_fields = [
        FormField(selector="#st-num", label="Street Number*", field_type="text", required=True),
        FormField(selector="#apt-opt", label="Apartment", field_type="text", required=False),
        FormField(selector="#postcode", label="Postcode*", field_type="text", required=True),
    ]
    browser_empty = _FakeBrowser(steps=[missing_fields])
    llm_empty = _FakeLLM([])
    rec_empty = asyncio.run(fill_application(job, cand_empty, browser=browser_empty, llm=llm_empty))
    assert llm_empty.calls == []
    assert browser_empty.filled == {}
    assert rec_empty.unanswered_fields == ["Street Number*", "Postcode*"]


def test_phase2_zero_token_form_edge_cases() -> None:
    cand = _SAMPLE_CANDIDATE.model_copy(
        update={
            "email": "resume.only@example.test",
            "phone_number": "+1 (403) 555-0199",
            "skills": [Skill(name="SQL"), Skill(name="Python"), Skill(name="Excel")],
            "experience": [
                Experience(
                    company="NorthStar Logistics",
                    title="Operations Analyst",
                    start="2023-03",
                    end="Present",
                    location="Calgary, AB",
                    key_takeaways=["Cut picking errors by 22%."],
                ),
                Experience(
                    company="Prairie Depot",
                    title="Inventory Coordinator",
                    start="2021-05",
                    end="2023-02",
                    location="Calgary, AB",
                ),
            ],
            "education": [
                Education(
                    school="University of Calgary",
                    level="Bachelor",
                    degree="BCom",
                    field_of_study="Supply Chain",
                    start="2017-09",
                    end="2021-04",
                )
            ],
        }
    )
    job = Job(title="Operations Analyst", company="Prairie Freight Co.", job_url="https://example.test/zero-tok")
    fields = [
        FormField(selector="#email", label="Email Address*", field_type="text", required=True),
        FormField(
            selector="#cc",
            label="Phone Country Code",
            field_type="select",
            options=["Canada (+1)", "United Kingdom (+44)"],
            required=True,
        ),
        FormField(selector="#phone", label="Phone Number*", field_type="text", required=True),
        FormField(selector="#d-iso", label="Start Date", field_type="date", required=True),
        FormField(selector="#d-us", label="Available Date", field_type="text", placeholder="MM/DD/YYYY"),
        FormField(selector="#d-eu", label="Application Date", field_type="text", placeholder="DD/MM/YYYY"),
        FormField(selector="#d-my", label="Earliest Start", field_type="text", placeholder="MM/YYYY"),
        FormField(
            selector="#d-month",
            label="Start Month",
            field_type="select",
            options=[
                "January",
                "February",
                "March",
                "April",
                "May",
                "June",
                "July",
                "August",
                "September",
                "October",
                "November",
                "December",
            ],
        ),
        FormField(selector="#d-year", label="Start Year", field_type="text"),
        FormField(
            selector="#skills",
            label="Skills",
            field_type="text",
            is_multi_select=True,
        ),
        FormField(
            selector="#consent-ok",
            label="I certify that all information provided is true and complete and acknowledge the privacy policy.",
            field_type="checkbox",
            required=True,
        ),
        FormField(
            selector="#consent-bg",
            label="I consent to a criminal background check.",
            field_type="checkbox",
            required=True,
        ),
        FormField(selector="#w0-title", label="Job Title", field_type="text", section="work_experience_0"),
        FormField(selector="#w0-co", label="Company", field_type="text", section="work_experience_0"),
        FormField(
            selector="#w0-cur",
            label="I currently work here",
            field_type="checkbox",
            section="work_experience_0",
        ),
        FormField(selector="#e0-school", label="School", field_type="text", section="education_0"),
        FormField(
            selector="#e0-deg",
            label="Degree",
            field_type="select",
            options=["Bachelor", "Master"],
            section="education_0",
        ),
    ]
    extra_work = [
        FormField(selector="#w1-title", label="Job Title", field_type="text", section="work_experience_1"),
        FormField(selector="#w1-co", label="Company", field_type="text", section="work_experience_1"),
        FormField(
            selector="#w1-end-month",
            label="End Month",
            field_type="select",
            options=["January", "February", "March"],
            section="work_experience_1",
        ),
        FormField(selector="#w1-end-year", label="End Year", field_type="text", section="work_experience_1"),
    ]
    browser = _FakeBrowser(steps=[fields], repeater_extra_fields={"work_experience": extra_work})
    llm = _FakeLLM([])

    rec = asyncio.run(
        fill_application(
            job,
            cand,
            browser=browser,
            llm=llm,
            account_email_override="override@icloud.com",
        )
    )
    today = date.today()
    assert llm.calls == []
    assert browser.expanded_repeaters == [("work_experience", 2)]
    assert browser.filled["#email"] == "override@icloud.com"
    assert browser.filled["#cc"] == "Canada (+1)"
    assert browser.filled["#phone"] == "4035550199"
    assert browser.filled["#d-iso"] == today.isoformat()
    assert browser.filled["#d-us"] == today.strftime("%m/%d/%Y")
    assert browser.filled["#d-eu"] == today.strftime("%d/%m/%Y")
    assert browser.filled["#d-my"] == today.strftime("%m/%Y")
    assert browser.filled["#d-month"] == today.strftime("%B")
    assert browser.filled["#d-year"] == str(today.year)
    assert isinstance(browser.filled["#skills"], list) and "SQL" in browser.filled["#skills"]
    assert browser.filled["#consent-ok"] is True
    assert "#consent-bg" not in browser.filled
    assert "I consent to a criminal background check." in rec.unanswered_fields
    assert browser.filled["#w0-title"] == "Operations Analyst"
    assert browser.filled["#w0-co"] == "NorthStar Logistics"
    assert browser.filled["#w0-cur"] is True
    assert browser.filled["#w1-title"] == "Inventory Coordinator"
    assert browser.filled["#w1-co"] == "Prairie Depot"
    assert browser.filled["#w1-end-month"] == "February"
    assert browser.filled["#w1-end-year"] == "2023"
    assert browser.filled["#e0-school"] == "University of Calgary"
    assert browser.filled["#e0-deg"] == "Bachelor"


def test_phase2_custom_fields_chunked_at_twelve() -> None:
    cand = _SAMPLE_CANDIDATE
    job = Job(title="Operations Analyst", company="Prairie Freight Co.", job_url="https://example.test/chunk")
    custom_fields = [
        FormField(selector=f"#q{i}", label=f"Custom screening question {i}", field_type="text", required=True)
        for i in range(15)
    ]
    browser = _FakeBrowser(steps=[custom_fields])
    plan1 = FormFillPlan(answers=[FieldAnswer(selector=f"#q{i}", value=f"Answer {i}") for i in range(12)])
    plan2 = FormFillPlan(answers=[FieldAnswer(selector=f"#q{i}", value=f"Answer {i}") for i in range(12, 15)])
    llm = _FakeLLM([plan1, plan2])

    rec = asyncio.run(fill_application(job, cand, browser=browser, llm=llm))
    assert len(llm.calls) == 2
    assert len(browser.filled) == 15
    assert rec.unanswered_fields == []


def test_phase2_wizard_loop_validation_errors_and_password_retry(tmp_path: Path) -> None:
    from application.form_filler import MAX_WIZARD_STEPS

    assert MAX_WIZARD_STEPS == 5
    cand = _SAMPLE_CANDIDATE.model_copy(update={"email": "alex@example.test"})
    job = Job(title="Operations Analyst", company="Prairie Freight Co.", job_url="https://example.test/wizard")

    # 1. Duplicate signature breaks loop immediately; validation errors harvested
    stuck_field = [FormField(selector="#fname", label="First Name*", field_type="text", required=True)]
    browser_stuck = _FakeBrowser(
        steps=[stuck_field, stuck_field, stuck_field],
        validation_errors_by_step={1: ["Phone number is required"]},
    )
    llm = _FakeLLM([])
    rec_stuck = asyncio.run(fill_application(job, cand, browser=browser_stuck, llm=llm))
    assert browser_stuck.advanced_steps == 1
    assert "Phone number is required" in rec_stuck.validation_errors
    assert "Phone number is required" in rec_stuck.unanswered_fields

    # 2. Create Account retries once with ATS-safe alnum+!@#$% password on error
    cred_store = _temp_credential_vault(tmp_path)
    browser_auth = _FakeBrowser(
        steps=[[FormField(selector="#fname", label="First Name*", field_type="text", required=True)]],
        auth_screens=["create_account"],
        create_account_results=[("error", "Invalid special character"), ("ok", "")],
    )
    rec_auth = asyncio.run(fill_application(job, cand, browser=browser_auth, llm=_FakeLLM([]), credentials=cred_store))
    assert len(browser_auth.created_accounts) == 2
    retry_pw = browser_auth.created_accounts[1][1]
    assert set(retry_pw) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789!@#$%")
    assert browser_auth.filled == {"#fname": "Alex"}
    assert rec_auth.unanswered_fields == []


def test_phase2_eligibility_remote_country_city_distance_and_sponsorship() -> None:
    from domain.candidate import WorkAuthorization

    cand = Candidate(
        first_name="Alex",
        last_name="Rivera",
        seniority="Mid",
        location=Location(city="Calgary", province="AB", country_code="CA"),
        skills=[Skill(name="Python")],
        work_authorizations=[WorkAuthorization(country_code="CA", authorized=True, sponsorship_required=True)],
    )

    # 1. Remote - US Only blocks CA candidate
    us_remote = Job(
        title="Backend Engineer (Remote - US Only)",
        company="USCo",
        seniority="Mid",
        is_remote=True,
        work_mode="Remote",
        required_skills=["Python"],
    )
    rep_remote = match_candidate_to_job(cand, us_remote)
    assert rep_remote.decision == "no-apply"
    assert any("US" in r for r in rep_remote.reasons)

    # 2. Same-province distant-city Onsite/Hybrid caps at "review"
    edmonton_hybrid = Job(
        title="Backend Engineer",
        company="AlbertaCo",
        seniority="Mid",
        is_remote=False,
        work_mode="Hybrid",
        location=Location(city="Edmonton", province="AB", country_code="CA"),
        required_skills=["Python"],
    )
    rep_city = match_candidate_to_job(cand, edmonton_hybrid)
    assert rep_city.decision == "review"
    assert any("Edmonton" in r for r in rep_city.reasons)

    # 3. Negative sponsorship clause with sponsorship_required=True flags conflict
    no_sponsor_job = Job(
        title="Backend Engineer",
        company="LocalCo",
        seniority="Mid",
        is_remote=False,
        work_mode="Onsite",
        location=Location(city="Calgary", province="AB", country_code="CA"),
        required_skills=["Python"],
        company_summary="Must be authorized to work in Canada without sponsorship.",
    )
    rep_spon = match_candidate_to_job(cand, no_sponsor_job)
    assert rep_spon.decision == "no-apply"
    assert any("sponsorship" in r.casefold() for r in rep_spon.reasons)


def test_phase3_ollama_client_health_timeout_and_one_shot_schema_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error

    from infrastructure import ollama_client as oc

    class _FakeResp:
        def __init__(self, payload: dict[str, Any], status: int = 200) -> None:
            self._body = json.dumps(payload).encode("utf-8")
            self.status = status

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    client = oc.OllamaLLMClient(base_url="http://127.0.0.1:11434", timeout=42.0)

    monkeypatch.setattr(
        oc.urllib.request,
        "urlopen",
        lambda url, timeout=5.0: _FakeResp({"models": [{"name": "qwen3:8b"}, {"name": "qwen3:14b"}]}),
    )
    ok, msg = client.check_health(("qwen3:8b", "qwen3:14b"))
    assert ok is True
    assert "ready" in msg.casefold()

    ok_missing, msg_missing = client.check_health(("qwen3:8b", "llama3:8b"))
    assert ok_missing is False
    assert "llama3:8b" in msg_missing

    def _raise_url_err(url: str, timeout: float = 5.0) -> Any:
        raise urllib.error.URLError("Connection refused")

    monkeypatch.setattr(oc.urllib.request, "urlopen", _raise_url_err)
    ok_down, msg_down = client.check_health(("qwen3:8b",))
    assert ok_down is False
    assert "unreachable" in msg_down.casefold()

    # Verify ChatOllama receives configured timeout in client_kwargs
    captured_kwargs: dict[str, Any] = {}

    class _FakeChatOllama:
        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.update(kwargs)

        def with_structured_output(
            self, schema: dict[str, Any], method: str = "json_schema", **kwargs: Any
        ) -> Any:
            return _FakeRunnable([{"bad": "payload"}, _SAMPLE_JOB.model_dump(mode="json")])

    class _FakeRunnable:
        def __init__(self, responses: list[Any]) -> None:
            self._responses = list(responses)
            self.prompts: list[str] = []

        async def ainvoke(self, prompt: str) -> Any:
            self.prompts.append(prompt)
            return self._responses.pop(0)

    monkeypatch.setenv("MODEL_EXTRACT", "qwen3:8b")
    monkeypatch.setattr(oc, "ChatOllama", _FakeChatOllama)
    recovered = asyncio.run(client.invoke("Extract job", Job, model_env="MODEL_EXTRACT"))
    assert isinstance(recovered, Job)
    assert captured_kwargs["client_kwargs"] == {"timeout": 42.0}

    # Verify max 1 repair retry (second invalid output raises ValidationError without looping)
    failing_runnable = _FakeRunnable([{"bad": 1}, {"still_bad": 2}, _SAMPLE_JOB.model_dump(mode="json")])
    client._runnables.clear()
    monkeypatch.setattr(client, "_get_runnable", lambda *_: failing_runnable)
    with pytest.raises(ValidationError):
        asyncio.run(client.invoke("Extract job", Job, model_env="MODEL_EXTRACT"))
    assert len(failing_runnable.prompts) == 2


def test_phase3_playwright_frames_shadow_alerts_repeaters_chips_and_jsonld() -> None:
    from infrastructure.playwright_helpers import (
        DETECT_BLOCKER_JS,
        DISMISS_COOKIE_BANNER_JS,
        EXPAND_REPEATER_JS,
        EXTRACT_FIELDS_JS,
        GET_VALIDATION_ERRORS_JS,
        HAS_SUBMIT_STOP_JS,
        READ_POSTING_JS,
    )

    class _FakeChipLocator:
        def __init__(self) -> None:
            self.filled: list[str] = []
            self.pressed: list[str] = []

        @property
        def first(self) -> _FakeChipLocator:
            return self

        async def scroll_into_view_if_needed(self) -> None:
            return None

        async def click(self) -> None:
            return None

        async def fill(self, value: str) -> None:
            self.filled.append(value)

        async def press(self, key: str) -> None:
            self.pressed.append(key)

        async def wait_for(self, **_: Any) -> None:
            raise TimeoutError("no popup")

    class _FakeChildFrame:
        url = "https://ats.example.test/embed"
        frame_selector = "#ats-frame"

        def __init__(self, *, submit: bool = False, blocker: str | None = None) -> None:
            self._submit = submit
            self._blocker = blocker
            self.expands = 0

        def is_detached(self) -> bool:
            return False

        async def evaluate(self, script: str, arg: Any = None) -> Any:
            if script == EXTRACT_FIELDS_JS:
                fields = [
                    {
                        "selector": "#emp_0",
                        "label": "Company",
                        "field_type": "text",
                        "options": [],
                        "required": True,
                        "current_value": "",
                        "section": "work_experience_0",
                    }
                ]
                for i in range(1, self.expands + 1):
                    fields.append(
                        {
                            "selector": f"#emp_{i}",
                            "label": "Company",
                            "field_type": "text",
                            "options": [],
                            "required": True,
                            "current_value": "",
                            "section": f"work_experience_{i}",
                        }
                    )
                return fields
            if script == HAS_SUBMIT_STOP_JS:
                return self._submit
            if script == DETECT_BLOCKER_JS:
                return self._blocker
            if script == GET_VALIDATION_ERRORS_JS:
                return ["Company is required"]
            if script == EXPAND_REPEATER_JS:
                self.expands += 1
                return True
            if script == DISMISS_COOKIE_BANNER_JS:
                return False
            return []

    class _FakeMainPage:
        url = "https://example.test/jobs/1"

        def __init__(self, child: _FakeChildFrame, *, login_wall: bool = False) -> None:
            self.frames = [self, child]
            self.main_frame = self
            self._login_wall = login_wall
            self.chip_loc = _FakeChipLocator()
            self.frame_locators_used: list[str] = []
            self.cookie_dismissed = False

        def is_closed(self) -> bool:
            return False

        async def bring_to_front(self) -> None:
            return None

        async def goto(self, url: str, **_: Any) -> None:
            self.url = url

        async def wait_for_load_state(self, *_: Any, **__: Any) -> None:
            return None

        async def wait_for_timeout(self, ms: int) -> None:
            return None

        def locator(self, selector: str) -> Any:
            return self.chip_loc

        def frame_locator(self, frame_sel: str) -> Any:
            self.frame_locators_used.append(frame_sel)
            return self

        async def evaluate(self, script: str, arg: Any = None) -> Any:
            if script == DISMISS_COOKIE_BANNER_JS:
                self.cookie_dismissed = True
                return True
            if script == EXTRACT_FIELDS_JS:
                return [
                    {
                        "selector": "#skills",
                        "label": "Skills",
                        "field_type": "text",
                        "options": [],
                        "required": False,
                        "current_value": "",
                        "is_multi_select": True,
                    }
                ]
            if script == HAS_SUBMIT_STOP_JS:
                return False
            if script == DETECT_BLOCKER_JS:
                return None
            if script == GET_VALIDATION_ERRORS_JS:
                return ["Email is invalid", "Company is required"]
            if script == EXPAND_REPEATER_JS:
                return False
            if script == READ_POSTING_JS:
                if self._login_wall:
                    return {
                        "title": "Sign In",
                        "company": "",
                        "location": "",
                        "description": "",
                        "login_wall": True,
                    }
                return {
                    "title": "Senior Python Engineer",
                    "company": "NorthStar",
                    "location": "Toronto, ON, CA",
                    "description": "A" * 200,
                    "login_wall": False,
                }
            return None

    child = _FakeChildFrame(submit=True, blocker="CAPTCHA detected in iframe")
    page = _FakeMainPage(child)
    drv = PlaywrightFormDriver(headless=True)
    drv.page = page  # type: ignore[assignment]

    # Cross-frame submit stop & CAPTCHA detection
    assert asyncio.run(drv.has_final_submit()) is True
    assert asyncio.run(drv.detect_blocker()) == "CAPTCHA detected in iframe"

    # Extract fields across main doc + child iframe with frame_selector
    child._submit = False
    child._blocker = None
    fields = asyncio.run(drv.extract_fields())
    assert [f.selector for f in fields] == ["#skills", "#emp_0"]
    assert fields[0].frame_selector == ""
    assert fields[0].is_multi_select is True
    assert fields[1].frame_selector == "#ats-frame"
    assert fields[1].section == "work_experience_0"

    # Validation errors deduplicated across frames
    errors = asyncio.run(drv.get_validation_errors())
    assert errors == ["Email is invalid", "Company is required"]

    # Repeater expansion clicks safe Add button in child frame up to target_count
    count = asyncio.run(drv.expand_repeater_section("work_experience", 2))
    assert count == 2

    # Multi-select chip list[str] fill presses Enter for each chip
    asyncio.run(drv.fill("#skills", ["Python", "SQL"]))
    assert page.chip_loc.filled == ["Python", "SQL"]
    assert page.chip_loc.pressed == ["Enter", "Enter"]

    # Login-wall guard in read_job_posting returns empty description immediately
    wall_page = _FakeMainPage(child, login_wall=True)
    drv.page = wall_page  # type: ignore[assignment]

    async def _noop_ensure() -> Any:
        return None

    drv._ensure_context = _noop_ensure  # type: ignore[method-assign]
    posting = asyncio.run(drv.read_job_posting("https://example.test/gated"))
    assert posting["description"] == ""
    assert posting.get("login_wall") is True
    assert wall_page.cookie_dismissed is True


def test_phase3_mcp_browser_driver_persistent_session_and_5tool_bounds(tmp_path: Path) -> None:
    from infrastructure.mcp_browser_server import (
        ALLOWED_TOOLS,
        McpBrowserFormDriver,
        create_browser_mcp_server,
    )

    fields = [
        FormField(selector="#skills", label="Skills", field_type="text", is_multi_select=True),
    ]
    inner = _FakeBrowser(steps=[fields])
    server = create_browser_mcp_server(inner)
    driver = McpBrowserFormDriver(inner, server=server)

    async def _exercise_single_session() -> tuple[int, int, list[str]]:
        await driver.open("https://example.test/jobs/99")
        first_client_id = id(driver._client)
        extracted = await driver.extract_fields()
        await driver.fill("#skills", ["Python", "SQL"])
        second_client_id = id(driver._client)
        await driver.close()
        assert driver._client is None
        return first_client_id, second_client_id, [f.selector for f in extracted]

    cid1, cid2, selectors = asyncio.run(_exercise_single_session())
    assert cid1 == cid2
    assert selectors == ["#skills"]
    assert inner.filled == {"#skills": ["Python", "SQL"]}
    assert ALLOWED_TOOLS == frozenset({"open_job", "extract_fields", "fill_field", "upload_file", "close_browser"})

    # Security hardening: upload_file rejects non-PDF, dotfiles, and credentials/ paths
    from infrastructure.playwright_driver import validate_upload_pdf_path
    from infrastructure.playwright_helpers import READ_POSTING_JS

    assert "DOMParser" in READ_POSTING_JS and "innerHTML =" not in READ_POSTING_JS

    env_file = tmp_path / ".env"
    env_file.write_text("SECRET=1", encoding="utf-8")
    cred_dir = tmp_path / "credentials"
    cred_dir.mkdir()
    cred_pdf = cred_dir / "leak.pdf"
    cred_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    txt_file = tmp_path / "notes.txt"
    txt_file.write_text("hi", encoding="utf-8")

    for forbidden_path in (env_file, cred_pdf, txt_file):
        with pytest.raises(ValueError):
            validate_upload_pdf_path(forbidden_path)




def test_confirmation_checkbox_auto_checked_without_blocking() -> None:
    cand = _SAMPLE_CANDIDATE.model_copy(update={"email": "alex@example.test"})
    job = Job(title="Full Stack Developer", company="NorthStar Air", job_url="https://example.test/apply-confirm")

    for lbl in ("I Confirm", "I Confirm*", "Confirm", "I Agree", "I Accept", "Yes, I Confirm", "I confirm the above"):
        ans = match_standard_field(
            FormField(selector="#cb", label=lbl, field_type="checkbox", required=True),
            cand,
        )
        assert ans is not None and ans.value is True and not ans.needs_human, f"Expected auto-check for {lbl!r}"

    # EEO / background-check confirmation still escalates; screening/qualification checkbox stays out of fast-path
    bg_ans = match_standard_field(
        FormField(
            selector="#bg",
            label="I confirm I consent to a criminal background check",
            field_type="checkbox",
            required=True,
        ),
        cand,
    )
    assert bg_ans is not None and bg_ans.needs_human is True and bg_ans.value is None
    assert (
        match_standard_field(
            FormField(
                selector="#cpa",
                label="I confirm I hold an active CPA license",
                field_type="checkbox",
                required=True,
            ),
            cand,
        )
        is None
    )

    step0 = [
        FormField(selector="#fname", label="First Name*", field_type="text", required=True),
        FormField(selector="#confirm", label="I Confirm", field_type="checkbox", required=True),
    ]
    step1 = [FormField(selector="#email", label="Email*", field_type="text", required=True)]
    browser = _FakeBrowser(steps=[step0, step1])
    llm = _FakeLLM([])

    rec = asyncio.run(fill_application(job, cand, browser=browser, llm=llm))
    assert llm.calls == []
    assert browser.filled == {"#fname": "Alex", "#confirm": True, "#email": "alex@example.test"}
    assert browser.advanced_steps == 1
    assert rec.unanswered_fields == []




def test_candidate_interest_inference_normalizes_and_bounds() -> None:
    inferred = CandidateInterestInference(
        candidate_interests=["  Data Engineering ", "", "data   engineering", "MLOps", "   "]
    )
    assert inferred.candidate_interests == ["Data Engineering", "MLOps"]

    with pytest.raises(ValidationError):
        CandidateInterestInference(candidate_interests=[f"topic-{i}" for i in range(25)])


def test_phase2_extraction_deterministic_profile_and_cached_interests(tmp_path: Path) -> None:
    from application.extraction import extract_candidate

    synthetic_resume = (
        "Jordan Blake\n"
        "Toronto, ON | jordan.blake@example.test | 416-555-0188\n"
        "Experience\n"
        "Operations Analyst, NorthStar Logistics, Toronto, ON (2023-03 - Present)\n"
        "- Built SQL and Python reporting pipelines, cutting errors by 22%.\n"
        "Skills\n"
        "SQL, Python, Excel\n"
    )

    class _FakeResumeParser:
        def parse(self, path: Path | str) -> ParsedResume:
            return ParsedResume(sha256="sha-jordan-v1", text=synthetic_resume, links=())

    cache = JsonFileCache(tmp_path / "cache")
    llm = _FakeLLM([CandidateInterestInference(candidate_interests=["Supply Chain Analytics", "SQL"])])

    cand1 = asyncio.run(extract_candidate("resume.pdf", parser=_FakeResumeParser(), llm=llm, cache=cache))
    assert cand1.first_name == "Jordan"
    assert cand1.last_name == "Blake"
    assert cand1.has_skill("Python")
    assert "Supply Chain Analytics" in cand1.interests
    assert llm.calls == [(CandidateInterestInference, 256)]

    # Second call with same résumé sha256 + model + schema hits cache -> 0 LLM calls
    llm_cached = _FakeLLM([])
    cand2 = asyncio.run(extract_candidate("resume.pdf", parser=_FakeResumeParser(), llm=llm_cached, cache=cache))
    assert cand2.interests == cand1.interests
    assert llm_cached.calls == []


def test_phase2_6node_orchestrator_interrupts_persists_before_popleft_and_roundtrips(tmp_path: Path) -> None:
    from langgraph.checkpoint.memory import MemorySaver

    from application.orchestrator import ProperSearchState, build_default_serde, build_proper_search_workflow

    cand = _SAMPLE_CANDIDATE.model_copy(update={"email": "alex@example.test", "phone_number": "416-555-0100"})
    exp_key = cand.experience_keys()[0]
    good_delta = TailoringDelta(
        summary=_SAMPLE_TAILORED_RESUME.summary,
        experience_bullets={
            exp_key: [
                "Decreased picking errors by 22% through daily cycle counting and SQL reporting.",
                "Built automated Python checks for warehouse inventory reconciliation.",
            ]
        },
        supported_skills=["SQL", "Python"],
    )

    # Job 1: triggers `review` (requires Kubernetes) -> user skips -> `review_declined`
    # Job 2: `apply` -> sensitive EEO field bypasses LLM -> `review_submission` -> user marks applied
    postings = [
        {
            "site": "indeed",
            "title": "Operations Analyst",
            "company": "Alpha Corp",
            "location": "Calgary, AB",
            "job_url": "https://jobs.example.test/alpha-apply",
            "description": "Requires SQL and Python.",
        },
        {
            "site": "indeed",
            "title": "Operations Analyst",
            "company": "Beta Corp",
            "location": "Calgary, AB",
            "job_url": "https://jobs.example.test/beta-review",
            "description": "Requires SQL, Python, and Docker.",
        },
    ]

    class _DummyParser:
        def parse(self, path: Path | str) -> ParsedResume:
            return ParsedResume(sha256="sha-dummy", text="", links=())

    class _DummyScraper:
        def scrape(self, search: SearchQuery, **kwargs: Any) -> list[dict[str, Any]]:
            return postings

    browser = _FakeBrowser(
        fields=[
            FormField(selector="#fname", label="First Name", field_type="text", required=True),
            FormField(selector="#eeo", label="Gender / Race", field_type="select", options=["Decline"], required=False),
        ]
    )
    applied_store = _FakeApplicationStore()
    skipped_store = _FakeSkippedStore()
    checkpointer = MemorySaver(serde=build_default_serde())
    llm = _FakeLLM([good_delta, _SAMPLE_COVER_LETTER])

    workflow = build_proper_search_workflow(
        parser=_DummyParser(),
        llm=llm,
        scraper=_DummyScraper(),
        package_renderer=_FakePackageRenderer(),
        applied_store=applied_store,
        skipped_store=skipped_store,
        browser=browser,
        checkpointer=checkpointer,
    )
    config = {"configurable": {"thread_id": "phase2-6node"}}
    initial = ProperSearchState(
        candidate=cand,
        raw_postings=postings,
        output_dir=str(tmp_path / "out"),
        auto_fill=True,
        quota=5,
    )

    # First job (Alpha Corp) -> approve_review_job -> approve -> tailor + fill (sensitive EEO bypasses LLM)
    paused_approve = asyncio.run(workflow.ainvoke(initial, config=config))
    payload_approve = paused_approve["__interrupt__"][0].value
    assert payload_approve["stage"] == "approve_review_job"
    assert payload_approve["company"] == "Alpha Corp"

    paused_submit = asyncio.run(workflow.ainvoke(Command(resume="approve"), config=config))
    payload1 = paused_submit["__interrupt__"][0].value
    assert payload1["stage"] == "review_submission"
    assert payload1["company"] == "Alpha Corp"
    assert "Gender / Race" not in payload1["unanswered_fields"]
    assert llm.calls == [(TailoringDelta, 2048), (CoverLetter, 1536)]  # Sensitive field bypassed LLM

    # Confirm applied -> persists before popleft() -> advances to Beta Corp -> approve_review_job
    paused_review = asyncio.run(workflow.ainvoke(Command(resume={"outcome": "applied"}), config=config))
    assert applied_store.get_by_url("https://jobs.example.test/alpha-apply").status == "applied"  # type: ignore[union-attr]
    payload2 = paused_review["__interrupt__"][0].value
    assert payload2["stage"] == "approve_review_job"
    assert payload2["company"] == "Beta Corp"

    # Skip Beta Corp -> persists `review_declined` before popleft() -> ends
    done = asyncio.run(workflow.ainvoke(Command(resume="skip"), config=config))
    assert "__interrupt__" not in done
    assert skipped_store.get_by_url(url="https://jobs.example.test/beta-review").reason == "review_declined"  # type: ignore[union-attr]
    assert done["job_results"] == []
    assert done["processed_count"] == 1


def test_phase2_deque_msgpack_allowlist_characterization() -> None:
    from collections import deque

    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

    from application.orchestrator import build_default_serde

    job = Job(title="Operations Analyst", company="Prairie Freight Co.", job_url="https://jobs.example.test/1")
    ranked = RankedJob(job=job, canonical_url="https://jobs.example.test/1", fit_score=90)

    # Production default_serde round-trips list[RankedJob] and does NOT allowlist collections.deque
    prod_serde = build_default_serde()
    assert ("collections", "deque") not in prod_serde._allowed_msgpack_modules  # type: ignore[attr-defined]
    encoded_list = prod_serde.dumps_typed([ranked])
    decoded_list = prod_serde.loads_typed(encoded_list)
    assert isinstance(decoded_list, list)
    assert decoded_list[0] == ranked

    # Characterize direct deque serialization with/without ("collections", "deque") in allowlist
    dq = deque([ranked])
    encoded_dq_without = prod_serde.dumps_typed(dq)
    decoded_dq_without = prod_serde.loads_typed(encoded_dq_without)
    assert encoded_dq_without[0] == "msgpack"
    assert isinstance(decoded_dq_without, deque)
    assert list(decoded_dq_without) == [ranked]

    deque_serde = JsonPlusSerializer(
        allowed_msgpack_modules=[
            ("collections", "deque"),
            ("domain.job", "Job"),
            ("domain.search", "RankedJob"),
        ]
    )
    encoded_dq_ok = deque_serde.dumps_typed(dq)
    decoded_dq_ok = deque_serde.loads_typed(encoded_dq_ok)
    assert isinstance(decoded_dq_ok, deque)
    assert list(decoded_dq_ok) == [ranked]


def test_phase3_ollama_client_hardware_limits_and_single_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import BaseModel

    from domain.candidate import CandidateInterestInference
    from domain.tailoring import TailoringDelta
    from infrastructure.ollama_client import OllamaLLMClient

    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("OLLAMA_NUM_CTX", "32768")
    monkeypatch.setenv("MODEL_EXTRACT", "qwen3:14b")
    client = OllamaLLMClient(base_url="http://127.0.0.1:11434")

    assert client.effective_num_ctx() == 8192
    assert client.effective_num_predict(CandidateInterestInference, 2048) == 256
    assert client.effective_num_predict(CandidateInterestInference, None) == 256
    assert client.effective_num_predict(TailoringDelta, 4096) == 2048
    assert client.effective_num_predict(TailoringDelta, 1024) == 1024

    class _Box(BaseModel):
        value: int

    class _RepairRunnable:
        def __init__(self) -> None:
            self.calls = 0

        async def ainvoke(self, prompt: str) -> dict[str, Any]:
            self.calls += 1
            if self.calls == 1:
                return {"value": "not-an-int"}
            return {"value": 7}

    fake_runnable = _RepairRunnable()
    monkeypatch.setattr(client, "_get_runnable", lambda *args, **kwargs: fake_runnable)
    res = asyncio.run(client.invoke("extract", _Box, model_env="MODEL_EXTRACT", num_predict=64))
    assert res.value == 7
    assert fake_runnable.calls == 2


def test_phase3_fastmcp_browser_and_email_security_boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp import Client

    from infrastructure.gmail_mcp_client import GmailMcpVerificationReader
    from infrastructure.icloud_mcp_client import ICloudMcpVerificationReader
    from infrastructure.mcp_browser_server import create_browser_mcp_server

    server = create_browser_mcp_server(driver=_FakeBrowser())

    async def _list_tools() -> set[str]:
        async with Client(server) as client:
            tools = await client.list_tools()
            return {t.name for t in tools}

    tool_names = asyncio.run(_list_tools())
    assert tool_names == {"open_job", "extract_fields", "fill_field", "upload_file", "close_browser"}
    assert "submit_application" not in tool_names
    assert "click_any_selector" not in tool_names
    assert "evaluate_arbitrary_js" not in tool_names

    assert GmailMcpVerificationReader.ALLOWED_TOOLS == frozenset({"search_emails", "read_email"})
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("ICLOUD_MCP_COMMAND", "icloud-mcp")
    icloud = ICloudMcpVerificationReader(username="user@icloud.com")
    assert icloud.build_server_params().env["ICLOUD_ENABLE_WRITES"] == "0"




def test_json_file_cache_validates_traversal_and_writes_atomically_0600(tmp_path: Path) -> None:
    import stat

    cache = JsonFileCache(tmp_path / "cache")
    model = CandidateInterestInference(candidate_interests=["Operations", "SQL"])
    saved = cache.save("candidate_interests", "sha256-abc123", model)

    assert saved == tmp_path / "cache" / "candidate_interests" / "sha256-abc123.json"
    assert saved.is_file()
    assert not saved.with_suffix(".tmp").exists()
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600

    loaded = cache.load("candidate_interests", "sha256-abc123", CandidateInterestInference)
    assert loaded == model

    for bad_ns, bad_key in [
        ("../escape", "valid"),
        ("valid", "../escape"),
        ("a/b", "valid"),
        ("valid", "a\\b"),
        (".", "valid"),
        ("..", "valid"),
        ("valid", ".."),
        ("", "valid"),
        ("valid", ""),
        ("/etc", "passwd"),
    ]:
        with pytest.raises(ValueError):
            cache.save(bad_ns, bad_key, model)
        with pytest.raises(ValueError):
            cache.load(bad_ns, bad_key, CandidateInterestInference)


def test_incremental_candidate_answers_and_credential_provenance() -> None:
    candidate = Candidate(first_name="Alex", last_name="Example")
    assert Candidate.model_validate(candidate.model_dump(exclude={"learned_answers"})).learned_answers == {}
    assert SiteCredential(site_key="example.test", email="a@example.test", password="secret").source == "llm_signup"
    browser_credential = SiteCredential(
        site_key="example.test", email="a@example.test", password="secret", source="user_browser"
    )
    assert browser_credential.source == "user_browser"
    prompt = ProfileFieldPrompt(
        key="work_authorization_ca", selector="#auth", label="Authorized to work?", field_type="checkbox"
    )
    updated = candidate.apply_single_answer(prompt, "no")
    assert updated.work_auth_for("CA").authorized is False
    assert updated.learned_answers["work_authorization_ca"].value is False
    custom = ProfileFieldPrompt(key="Notice Period!", selector="#notice", label=" Notice  period ", field_type="text")
    updated = updated.apply_single_answer(custom, "Two weeks").apply_single_answer(custom, "One week")
    assert updated.learned_answers["notice_period"].value == "One week"
    assert updated.learned_answers["notice_period"].label == "Notice period"
    assert updated.work_auth_for("CA").authorized is False
    assert candidate.learned_answers == {}
    profile = StoredCandidateProfile(
        profile_id="example", resume_path="resume.pdf", resume_sha256="a" * 64, candidate=updated, updated_at="now"
    )
    assert profile.candidate == updated
    with pytest.raises(ValidationError):
        LearnedFieldAnswer(question_key="  !!! ", label="label", value="x", updated_at="now")
    with pytest.raises(ValidationError):
        StoredCandidateProfile(
            profile_id=" ", resume_path="", resume_sha256="a" * 64, candidate=candidate, updated_at="now"
        )
    with pytest.raises(ValueError):
        updated.apply_single_answer(prompt, "perhaps")


@pytest.mark.parametrize("sponsorship_first", [False, True])
def test_single_answers_preserve_unknown_sponsorship_and_reconcile(sponsorship_first: bool) -> None:
    from domain.application import resolve_deterministic_field
    from domain.candidate import WorkAuthorization

    authorization = ProfileFieldPrompt(
        key="work_authorization_ca", selector="#auth", label="Authorized to work in Canada?", field_type="radio"
    )
    sponsorship = ProfileFieldPrompt(
        key="work_authorization_ca", selector="#sponsor", label="Require sponsorship in Canada?", field_type="radio"
    )
    field = FormField(selector="#sponsor", label=sponsorship.label, field_type="radio", options=["Yes", "No"])
    candidate = Candidate(first_name="Alex", last_name="Example")
    assert WorkAuthorization(country_code="CA", authorized=True).sponsorship_required is None
    if sponsorship_first:
        candidate = candidate.apply_single_answer(sponsorship, "no")
        assert resolve_deterministic_field(field, candidate).value == "No"
        candidate = candidate.apply_single_answer(authorization, "yes")
    else:
        candidate = candidate.apply_single_answer(authorization, "yes")
        assert isinstance(resolve_deterministic_field(field, candidate), ProfileFieldPrompt)
        candidate = candidate.apply_single_answer(sponsorship, "no")
    assert candidate.work_auth_for("CA").authorized is True
    assert candidate.work_auth_for("CA").sponsorship_required is False
    assert candidate.learned_answers["work_authorization_ca"].value is True
    assert candidate.learned_answers["work_authorization_ca_sponsorship"].value is False
    assert resolve_deterministic_field(field, candidate).value == "No"


def test_authorization_does_not_infer_sponsorship_and_combined_question_is_manual() -> None:
    from domain.application import resolve_deterministic_field
    from domain.candidate import _extract_work_authorizations

    candidate = Candidate(first_name="Alex", last_name="Example")
    for value in [True, False, "yes", "no"]:
        assert candidate.apply_profile_answers({"work_authorization_ca": value}).sponsorship_for("CA") is None
    assert _extract_work_authorizations("Authorized to work in Canada")[0].sponsorship_required is None
    field = FormField(selector="#both", label="Authorized to work in Canada without sponsorship?", field_type="radio")
    assert resolve_deterministic_field(field, candidate).needs_human is True


def test_sensitive_fields_never_reach_llm_or_browser() -> None:
    labels = [
        "Gender",
        "Race",
        "Veteran status",
        "Disability",
        "Visa status",
        "Require sponsorship?",
        "Salary expectation",
        "Date of birth",
        "SSN",
        "Background check",
        "Citizenship",
        "Are you a citizen?",
        "Work permit status",
        "Sexual orientation",
    ]
    fields = [FormField(selector=f"#field{i}", label=label, field_type="text") for i, label in enumerate(labels)]
    browser = _FakeBrowser(fields)
    llm = _FakeLLM([])
    candidate = Candidate(first_name="Alex", last_name="Example")
    job = Job(title="Developer", company="Example", job_url="https://example.test/apply")
    record = asyncio.run(fill_application(job, candidate, browser=browser, llm=llm))
    assert not llm.calls and not browser.filled
    assert all(label in record.unanswered_fields for label in labels)


@pytest.mark.parametrize(
    "label", ["Visa status", "Work permit status", "Citizenship", "Can you work without sponsorship?"]
)
def test_ambiguous_authorization_questions_require_manual_review(label: str) -> None:
    from domain.application import resolve_deterministic_field
    from domain.candidate import WorkAuthorization

    candidate = Candidate(
        first_name="Alex",
        last_name="Example",
        work_authorizations=[WorkAuthorization(country_code="CA", authorized=True, sponsorship_required=True)],
    )
    field = FormField(selector="#question", label=label, field_type="text")
    assert resolve_deterministic_field(field, candidate).needs_human is True
    prompt = ProfileFieldPrompt(key="work_authorization_ca", selector="#question", label=label, field_type="text")
    with pytest.raises(ValueError):
        candidate.apply_single_answer(prompt, "yes")


@pytest.mark.parametrize("ca,us", [(False, None), (True, None), (False, True), (None, None)])
def test_unknown_job_country_does_not_assume_sponsorship_jurisdiction(ca: bool | None, us: bool | None) -> None:
    from application.matching import _evaluate_eligibility
    from domain.candidate import WorkAuthorization

    auths = [
        WorkAuthorization(country_code=cc, authorized=True, sponsorship_required=value)
        for cc, value in [("CA", ca), ("US", us)]
        if value is not None
    ]
    candidate = Candidate(first_name="Alex", last_name="Example", work_authorizations=auths)
    job = Job(title="Developer", company="Example", company_summary="No sponsorship available.")
    blockers, flags = _evaluate_eligibility(candidate, job)
    assert not blockers
    assert any("Sponsorship" in flag for flag in flags)


def test_authorization_country_requires_label_or_job_country() -> None:
    from domain.application import resolve_deterministic_field
    from domain.candidate import WorkAuthorization

    candidate = Candidate(
        first_name="Alex",
        last_name="Example",
        location=Location(country_code="CA"),
        work_authorizations=[WorkAuthorization(country_code="CA", authorized=True)],
    )
    field = FormField(selector="#auth", label="Authorized to work?", field_type="radio")
    assert resolve_deterministic_field(field, candidate).needs_human is True
    us_job = Job(title="Developer", company="Example", location=Location(country_code="US"))
    assert resolve_deterministic_field(field, candidate, us_job).country_code == "US"
    field.label = "Authorized to work in Canada?"
    assert resolve_deterministic_field(field, candidate, us_job).value == "Yes"
    field.label = "Authorized to work in Canada and the United States?"
    assert resolve_deterministic_field(field, candidate, us_job).needs_human is True


def test_authorization_pronoun_us_uses_job_country() -> None:
    from domain.application import resolve_deterministic_field
    from domain.candidate import WorkAuthorization

    candidate = Candidate(
        first_name="Alex",
        last_name="Example",
        work_authorizations=[
            WorkAuthorization(country_code="CA", authorized=True),
            WorkAuthorization(country_code="US", authorized=False),
        ],
    )
    job = Job(title="Developer", company="Example", location=Location(country_code="CA"))
    field = FormField(selector="#auth", label="Are you authorized to work for us?", field_type="radio")
    assert resolve_deterministic_field(field, candidate, job).value == "Yes"
    assert resolve_deterministic_field(field, candidate).needs_human is True
    field.label = "Are you authorized to work in the US?"
    assert resolve_deterministic_field(field, candidate, job).value == "No"


def test_sensitive_control_context_blocks_llm_and_fill() -> None:
    fields = [
        FormField(selector="#one", label="Answer", placeholder="Hispanic or Latino?", field_type="text"),
        FormField(selector="#credit_check", label="Answer", field_type="text"),
        FormField(selector="#three", label="Answer", section="sexual_orientation", field_type="text"),
    ]
    browser = _FakeBrowser(fields)
    llm = _FakeLLM([])
    record = asyncio.run(
        fill_application(
            Job(title="Developer", company="Example", job_url="https://example.test/apply"),
            Candidate(first_name="Alex", last_name="Example"),
            browser=browser,
            llm=llm,
        )
    )
    assert not llm.calls and not browser.filled and "Answer" in record.unanswered_fields


def test_single_answer_updates_address_and_social_links() -> None:
    from domain.candidate import SocialLink

    candidate = Candidate(
        first_name="Alex",
        last_name="Example",
        location=Location(city="Toronto"),
        social_links=[SocialLink(link="https://example.test", website_name="Other", purpose="Profile")],
    )

    def prompt(key: str) -> ProfileFieldPrompt:
        return ProfileFieldPrompt(key=key, selector="#field", label=key, field_type="text")

    candidate = candidate.apply_single_answer(prompt("street_number"), "123")
    candidate = candidate.apply_single_answer(prompt("linkedin_url"), "https://linkedin.com/in/example")
    candidate = candidate.apply_single_answer(prompt("github_url"), "https://github.com/example")
    candidate = candidate.apply_single_answer(prompt("linkedin_url"), "https://linkedin.com/in/new-example")
    assert candidate.location.city == "Toronto" and candidate.location.street_number == 123
    assert [(item.website_name, item.link) for item in candidate.social_links] == [
        ("Other", "https://example.test"),
        ("GitHub", "https://github.com/example"),
        ("LinkedIn", "https://linkedin.com/in/new-example"),
    ]
    with pytest.raises(ValueError):
        candidate.apply_single_answer(prompt("street_number"), "not a number")
    with pytest.raises(ValueError):
        candidate.apply_single_answer(prompt("github_url"), "not a URL")


@pytest.mark.parametrize(
    "key,label,selector",
    [
        ("custom", "Social security number", "#q"),
        ("date_of_birth", "Answer", "#q"),
        ("custom", "Answer", "#background_check"),
        ("credit_check", "Answer", "#q"),
        ("ssn", "Answer", "#q"),
        ("custom", "Have you ever been convicted of a crime?", "#q"),
        ("custom", "When were you born?", "#q"),
        ("birth_year", "Answer", "#q"),
        ("custom", "Year of birth", "#q"),
        ("birth_month", "Answer", "#q"),
        ("custom", "When is your birthday?", "#q"),
        ("custom", "What year were you born?", "#q"),
        ("arrest_history", "Answer", "#q"),
        ("custom", "Have you ever been arrested?", "#q"),
    ],
)
def test_single_answer_rejects_hard_pii(key: str, label: str, selector: str) -> None:
    candidate = Candidate(first_name="Alex", last_name="Example")
    prompt = ProfileFieldPrompt(key=key, label=label, selector=selector, field_type="text")
    with pytest.raises(ValueError, match="must not be persisted"):
        candidate.apply_single_answer(prompt, "synthetic answer")
    assert candidate.learned_answers == {}


def test_conviction_and_annual_base_pay_are_escalated_before_llm() -> None:
    labels = [
        "Have you ever been convicted of a crime?",
        "What is your expected annual base pay?",
        "When were you born?",
        "Birth year",
        "Year of birth",
        "Birth month",
        "When is your birthday?",
        "What year were you born?",
        "Have you ever been arrested?",
        "Arrest history",
    ]
    fields = [FormField(selector=f"#q{i}", label=label, field_type="text") for i, label in enumerate(labels)]
    browser = _FakeBrowser(fields)
    llm = _FakeLLM([])
    record = asyncio.run(
        fill_application(
            Job(title="Developer", company="Example", job_url="https://example.test/apply"),
            Candidate(first_name="Alex", last_name="Example"),
            browser=browser,
            llm=llm,
        )
    )
    assert not llm.calls and not browser.filled
    assert all(label in record.unanswered_fields for label in labels)


def test_factual_numbers_excludes_learned_answer_values_and_timestamps() -> None:
    candidate = Candidate(
        first_name="Alex",
        last_name="Example",
        experience=[
            Experience(company="Example", title="Analyst", start="2020", key_takeaways=["Managed 25 projects"])
        ],
        learned_answers={
            "notice": LearnedFieldAnswer(
                question_key="notice", label="Notice", value="739 weeks", updated_at="2088-03-29T12:34:56Z"
            )
        },
    )
    numbers = candidate.factual_numbers()
    assert {"2020", "25"} <= numbers
    assert "739" not in numbers and "2088" not in numbers


def test_checkpoint_roundtrip_preserves_learned_answer() -> None:
    from typing import TypedDict

    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph

    from application.orchestrator import build_default_serde

    class State(TypedDict):
        candidate: Candidate

    builder = StateGraph(State)
    builder.add_node("retain", lambda state: state)
    builder.add_edge(START, "retain")
    builder.add_edge("retain", END)
    graph = builder.compile(checkpointer=MemorySaver(serde=build_default_serde()))
    prompt = ProfileFieldPrompt(key="notice_period", label="Notice period", selector="#notice", field_type="text")
    candidate = Candidate(first_name="Alex", last_name="Example").apply_single_answer(prompt, "Two weeks")
    config = {"configurable": {"thread_id": "synthetic-learned-answer"}}
    graph.invoke({"candidate": candidate}, config)
    restored = graph.get_state(config).values["candidate"]
    assert isinstance(restored.learned_answers["notice_period"], LearnedFieldAnswer)
    assert restored.learned_answers["notice_period"].value == "Two weeks"


def test_explicit_visa_sponsorship_answer_is_recorded() -> None:
    from domain.application import resolve_deterministic_field

    candidate = Candidate(first_name="Alex", last_name="Example")
    prompt = ProfileFieldPrompt(
        key="work_authorization_ca",
        label="Do you require visa sponsorship in Canada?",
        selector="#visa",
        field_type="radio",
    )
    candidate = candidate.apply_single_answer(prompt, "yes")
    assert candidate.sponsorship_for("CA") is True
    field = FormField(selector="#visa", label=prompt.label, field_type="radio")
    assert resolve_deterministic_field(field, candidate).value == "Yes"


@pytest.mark.parametrize("answer", ["yes", "no"])
def test_negated_authorization_requires_review_and_never_changes_candidate(answer: str) -> None:
    from domain.application import resolve_deterministic_field
    from domain.candidate import WorkAuthorization

    candidate = Candidate(
        first_name="Alex",
        last_name="Example",
        work_authorizations=[WorkAuthorization(country_code="CA", authorized=True)],
    )
    label = "Are you not authorized to work in Canada?"
    field = FormField(selector="#auth", label=label, field_type="radio", options=["Yes", "No"])
    assert resolve_deterministic_field(field, candidate).needs_human is True
    prompt = ProfileFieldPrompt(key="work_authorization_ca", selector="#auth", label=label, field_type="radio")
    with pytest.raises(ValueError, match="Negated authorization"):
        candidate.apply_single_answer(prompt, answer)
    assert candidate.work_auth_for("CA").authorized is True
    assert not candidate.learned_answers


@pytest.mark.parametrize("block_after_click", [False, True])
def test_verification_tab_stops_on_blocker_without_waiting_or_closing(
    monkeypatch: pytest.MonkeyPatch, block_after_click: bool
) -> None:
    import infrastructure.playwright_driver as driver_module

    class Page:
        def __init__(self) -> None:
            self.url = "https://example.test"
            self.clicked = False
            self.closed = False
            self.waits: list[int] = []

        def is_closed(self) -> bool:
            return self.closed

        async def bring_to_front(self) -> None:
            pass

        async def goto(self, url: str, **_: Any) -> None:
            self.url = url

        async def wait_for_timeout(self, ms: int) -> None:
            self.waits.append(ms)

        async def close(self) -> None:
            self.closed = True

        async def scroll_into_view_if_needed(self) -> None:
            pass

        async def click(self) -> None:
            self.clicked = True

        def as_element(self) -> Page:
            return self

    original, verification = Page(), Page()

    class Context:
        async def new_page(self) -> Page:
            return verification

    async def evaluate(page: Page, script: str, *args: Any, **kwargs: Any) -> Any:
        if script == driver_module.DETECT_BLOCKER_JS:
            return "CAPTCHA detected" if not block_after_click or page.clicked else None
        if script == driver_module.EXTRACT_FIELDS_JS:
            return []
        if script == driver_module.FIND_VERIFY_CONFIRM_CTA_JS:
            return page
        return False

    async def network_idle(page: Page, **kwargs: Any) -> None:
        pass

    monkeypatch.setattr(driver_module, "safe_evaluate", evaluate)
    monkeypatch.setattr(driver_module, "wait_for_network_idle", network_idle)
    driver = PlaywrightFormDriver()
    driver.page = original  # type: ignore[assignment]
    driver.context = Context()  # type: ignore[assignment]
    assert asyncio.run(driver.open_verification_link("https://example.test/verify")) is False
    assert driver.page is verification and not verification.closed and not original.closed
    assert verification.clicked is block_after_click
    assert verification.waits == ([800] if block_after_click else [])
    assert asyncio.run(driver.detect_blocker()) == "CAPTCHA detected"


@pytest.mark.parametrize("entry", [True, False])
def test_wizard_click_stops_before_wait_on_blocker(monkeypatch: pytest.MonkeyPatch, entry: bool) -> None:
    import infrastructure.playwright_driver as driver_module

    class Page:
        url = "https://example.test"
        clicked = False
        waits = 0

        def is_closed(self) -> bool:
            return False

        async def wait_for_timeout(self, _: int) -> None:
            self.waits += 1

        async def scroll_into_view_if_needed(self) -> None:
            pass

        async def evaluate(self, *_: Any) -> None:
            pass

        async def click(self) -> None:
            self.clicked = True

        def as_element(self) -> Page:
            return self

    page = Page()

    async def evaluate(target: Page, script: str, *args: Any, **kwargs: Any) -> Any:
        if script == driver_module.DETECT_BLOCKER_JS:
            return "CAPTCHA detected" if target.clicked else None
        if script in {driver_module.FIND_APPLY_CTA_JS, driver_module.FIND_NEXT_STEP_CTA_JS}:
            return target
        if script == driver_module.EXTRACT_FIELDS_JS:
            return []
        return False

    monkeypatch.setattr(driver_module, "safe_evaluate", evaluate)
    driver = PlaywrightFormDriver()
    driver.page = page  # type: ignore[assignment]
    if entry:
        assert asyncio.run(driver.enter_application_form()) is False
    else:
        assert asyncio.run(driver.advance_step()) is True
    assert page.clicked and page.waits == 0
    status, message = asyncio.run(driver._wait_auth_outcome(page, "sign_in"))  # type: ignore[arg-type]
    assert status == "blocker" and "CAPTCHA" in message and page.waits == 0


def test_project_scope_applied_fingerprint_filter() -> None:
    from application.discovery import deduplicate_jobs

    postings = [{"company": "Example Ltd", "title": "Analyst", "location": "Toronto, ON",
                 "job_url": "https://jobs.example.test/one"}]
    assert deduplicate_jobs(postings, applied_fingerprints=frozenset({("example", "analyst", "toronto")})) == []


def test_project_scope_credential_not_allowlisted() -> None:
    from application.orchestrator import build_default_serde

    credential = SiteCredential(site_key="example.test", email="test@example.test", password="synthetic")
    serde = build_default_serde()
    assert not isinstance(serde.loads_typed(serde.dumps_typed(credential)), SiteCredential)


def test_project_scope_reuse_reset_and_applied_before_render(tmp_path: Path, monkeypatch: Any) -> None:
    import application.orchestrator as orchestration

    resume = tmp_path / "synthetic.pdf"
    resume.write_bytes(b"synthetic resume")
    candidate = _SAMPLE_CANDIDATE
    posting = {"company": "Example Ltd", "title": "Operations Analyst", "location": "Toronto, ON",
               "job_url": "https://jobs.example.test/applied", "description": "SQL and Python"}

    class Profiles:
        saved: list[Candidate] = []
        def load_active(self, *, resume_sha256: str, new_user: bool = False) -> Candidate | None:
            assert len(resume_sha256) == 64
            return None if new_user else candidate
        def save_active(self, value: Candidate, *, resume_path: str, resume_sha256: str) -> None:
            self.saved.append(value)

    class Applied(_FakeApplicationStore):
        def applied_fingerprints(self) -> set[tuple[str, str, str]]:
            return {("example", "operations analyst", "toronto")}

    class Parser:
        def parse(self, path: Path | str) -> ParsedResume:
            raise AssertionError("parser must not be used on a stored candidate")

    class Scraper:
        def scrape(self, search: SearchQuery, **kwargs: Any) -> list[dict[str, Any]]:
            return []

    extracted: list[str] = []
    async def extract(path: str, **kwargs: Any) -> Candidate:
        extracted.append(path)
        return candidate

    monkeypatch.setattr(orchestration, "extract_candidate", extract)
    profiles = Profiles()
    renderer = _FakePackageRenderer()
    workflow = orchestration.build_proper_search_workflow(
        parser=Parser(), llm=_FakeLLM([]), scraper=Scraper(), package_renderer=renderer,
        applied_store=Applied(), skipped_store=_FakeSkippedStore(), candidate_store=profiles,
    )
    for new_user in (False, True):
        result = asyncio.run(workflow.ainvoke(
            orchestration.ProperSearchState(resume_path=str(resume), new_user=new_user, raw_postings=[posting]),
            config={"configurable": {"thread_id": str(new_user)}},
        ))
        assert result["candidate"] == candidate
    assert extracted == [str(resume)]
    assert profiles.saved == [candidate]
    assert renderer.calls == []


def test_project_scope_single_answer_persists_then_review(tmp_path: Path, monkeypatch: Any) -> None:
    import application.orchestrator as orchestration
    from domain.application import FormFillOutcome, ProfileFieldPrompt

    posting = {"company": "Alpha Corp", "title": "Operations Analyst", "location": "Calgary, AB",
               "job_url": "https://jobs.example.test/one", "description": "SQL and Python"}
    prompt = ProfileFieldPrompt(key="notice_period", selector="#notice", label="Notice period", field_type="text")
    package = ApplicationPackage(
        resume_pdf=tmp_path / "resume.pdf", cover_letter_pdf=tmp_path / "letter.pdf",
        audit=TailoringAuditReport(rule_results={"one_page": True}, page_count=1, passed=True),
        quality=golden_report(),
    )
    calls: list[Candidate] = []
    saved: list[Candidate] = []

    async def tailor(*args: Any, **kwargs: Any) -> ApplicationPackage:
        return package

    async def fill(job: Job, candidate: Candidate, **kwargs: Any) -> FormFillOutcome:
        calls.append(candidate)
        return FormFillOutcome(
            record=ApplicationRecord(job_url=job.job_url, company=job.company, title=job.title),
            pending_profile_prompts=[prompt] if len(calls) == 1 else [],
        )

    class Profiles:
        def save_active(self, candidate: Candidate, *, resume_path: str, resume_sha256: str) -> None:
            saved.append(candidate)

    monkeypatch.setattr(orchestration, "tailor_application_package", tailor)
    monkeypatch.setattr(orchestration, "fill_application_with_retries", fill)
    workflow = orchestration.build_proper_search_workflow(
        parser=None, llm=_FakeLLM([]), scraper=None, package_renderer=_FakePackageRenderer(),
        applied_store=_FakeApplicationStore(), skipped_store=_FakeSkippedStore(), browser=_NeutralBrowser(),
        candidate_store=Profiles(),
    )
    config = {"configurable": {"thread_id": "single-answer"}}
    result = asyncio.run(workflow.ainvoke(
        orchestration.ProperSearchState(candidate=_SAMPLE_CANDIDATE, resume_path="synthetic.pdf",
                                        resume_sha256="a" * 64, raw_postings=[posting], auto_fill=True), config=config,
    ))
    if result["__interrupt__"][0].value["stage"] == "approve_review_job":
        result = asyncio.run(workflow.ainvoke(Command(resume="approve"), config=config))
    assert result["__interrupt__"][0].value["stage"] == "collect_single_field"
    result = asyncio.run(workflow.ainvoke(Command(resume="two weeks"), config=config))
    assert result["__interrupt__"][0].value["stage"] == "review_submission"
    assert saved[0].learned_answers["notice_period"].value == "two weeks"
    assert calls[1] == saved[0]


def test_project_scope_json_candidate_store_reuse_reset_and_modes(tmp_path: Path) -> None:
    from persistence.candidate_store import JsonCandidateStore

    store = JsonCandidateStore(tmp_path / "candidates.json")
    digest = "a" * 64
    candidate = _SAMPLE_CANDIDATE.model_copy(update={"phone_number": "416-555-0100"})
    assert store.load_active(resume_sha256=digest) is None
    store.save_active(candidate, resume_path="synthetic.pdf", resume_sha256=digest)
    assert store.load_active(resume_sha256=digest) == candidate
    assert store.load_active(resume_sha256="b" * 64) is None
    assert store.load_active(resume_sha256=digest, new_user=True) is None
    raw = json.loads((tmp_path / "candidates.json").read_text(encoding="utf-8"))
    assert raw[digest[:16]]["resume_sha256"] == digest
    assert stat.S_IMODE((tmp_path / "candidates.json").stat().st_mode) == 0o600
    store.clear()
    assert store.load_active(resume_sha256=digest) is None


def test_project_scope_json_candidate_store_ignores_profiles_from_an_older_parser(tmp_path: Path) -> None:
    from persistence.candidate_store import JsonCandidateStore

    store_path = tmp_path / "candidates.json"
    digest = "a" * 64
    legacy_profile = {
        "profile_id": digest[:16],
        "resume_path": "synthetic.pdf",
        "resume_sha256": digest,
        "candidate": _SAMPLE_CANDIDATE.model_dump(mode="json"),
        "updated_at": "now",
    }
    store_path.write_text(json.dumps({digest[:16]: legacy_profile}), encoding="utf-8")

    store = JsonCandidateStore(store_path)
    assert store.load_active(resume_sha256=digest) is None
    store.save_active(_SAMPLE_CANDIDATE, resume_path="synthetic.pdf", resume_sha256=digest)
    assert store.load_active(resume_sha256=digest) == _SAMPLE_CANDIDATE


def test_project_scope_json_application_store_applied_sets_and_0600(tmp_path: Path) -> None:
    from persistence.application_store import JsonApplicationStore

    store = JsonApplicationStore(tmp_path / "applications.json")
    store.save(
        ApplicationRecord(
            job_url="https://jobs.example.test/one?utm_source=linkedin",
            company="Example Ltd",
            title="Operations Analyst",
            location="Toronto, ON",
            status="applied",
        )
    )
    assert store.applied_urls() == {"https://jobs.example.test/one"}
    assert store.applied_fingerprints() == {("example", "operations analyst", "toronto")}
    assert store.get_by_url("https://jobs.example.test/one/") is not None
    store.save(
        ApplicationRecord(
            job_url="https://jobs.example.test/two",
            company="Beta Inc",
            title="Data Analyst",
            location="Calgary, AB",
            status="skipped",
        )
    )
    assert "https://jobs.example.test/two" not in store.applied_urls()
    assert len(store.applied_fingerprints()) == 1
    assert stat.S_IMODE((tmp_path / "applications.json").stat().st_mode) == 0o600


def test_project_scope_json_skipped_job_store_0600_and_canonical_keying(tmp_path: Path) -> None:
    from persistence.skipped_job_store import JsonSkippedJobStore

    store = JsonSkippedJobStore(tmp_path / "skipped_jobs.json")
    store.save(
        record=SkippedJob(
            canonical_url="https://jobs.example.test/one",
            reason="duplicate",
            detail="Duplicate posting in batch",
        )
    )
    loaded = store.get_by_url(url="https://jobs.example.test/one/?utm_source=linkedin")
    assert loaded is not None and loaded.reason == "duplicate"
    assert store.get_by_url(url="https://jobs.example.test/other") is None
    assert stat.S_IMODE((tmp_path / "skipped_jobs.json").stat().st_mode) == 0o600


def test_project_scope_keyring_vault_encrypts_and_resolves_auth(tmp_path: Path) -> None:
    from infrastructure.credential_vault import KeyringEncryptedCredentialStore

    fake_keyring = _FakeKeyring()
    vault_path = tmp_path / "credentials" / "vault.enc"
    vault = KeyringEncryptedCredentialStore(vault_path, keyring_module=fake_keyring)
    assert vault.get("jobs.example.test") is None
    assert vault.needs_credentials("jobs.example.test", "none") == (False, None)
    lookups = fake_keyring.lookups
    assert vault.needs_credentials("jobs.example.test", "none") == (False, None)
    assert fake_keyring.lookups == lookups

    vault.save(
        SiteCredential(
            site_key="jobs.example.test",
            email="synthetic@example.test",
            password="Synthetic-Passw0rd!",
            source="llm_signup",
        )
    )
    vault.save(
        SiteCredential(
            site_key="jobs.example.test",
            email="browser@example.test",
            password="Browser-Passw0rd!",
            source="user_browser",
        )
    )
    ciphertext = vault_path.read_bytes()
    assert b"Synthetic-Passw0rd!" not in ciphertext
    assert b"synthetic@example.test" not in ciphertext
    assert stat.S_IMODE(vault_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(vault_path.parent.stat().st_mode) == 0o700

    reloaded = KeyringEncryptedCredentialStore(vault_path, keyring_module=fake_keyring)
    stored = reloaded.get("jobs.example.test")
    assert stored is not None and stored.password == "Synthetic-Passw0rd!"
    needs, credential = reloaded.needs_credentials("jobs.example.test", "sign_in")
    assert needs is True and credential is not None and credential.source == "llm_signup"
    browser_credential = reloaded.get("jobs.example.test", email="browser@example.test")
    assert browser_credential is not None and browser_credential.source == "user_browser"
    assert reloaded.needs_credentials("other.example.test", "create_account") == (True, None)


def test_project_scope_capture_browser_login_same_site_and_challenge_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from infrastructure.playwright_driver import PlaywrightFormDriver

    state: dict[str, Any] = {"screen": "sign_in", "blocker": None}

    class _Page:
        url = "https://jobs.example.test/login"

        def is_closed(self) -> bool:
            return False

        async def evaluate(self, expression: str, arg: Any = None) -> Any:
            state["screen"] = None
            return {"email": "synthetic@example.test", "password": "Synthetic-Passw0rd!"}

        async def wait_for_timeout(self, ms: int) -> None:
            return None

    async def fake_screen() -> Any:
        return state["screen"]

    async def fake_blocker() -> Any:
        return state["blocker"]

    driver = PlaywrightFormDriver()
    driver.page = _Page()  # type: ignore[assignment]
    monkeypatch.setattr(driver, "detect_auth_screen", fake_screen)
    monkeypatch.setattr(driver, "detect_blocker", fake_blocker)

    assert asyncio.run(driver.capture_browser_login("other.example.test")) is None
    captured = asyncio.run(driver.capture_browser_login("jobs.example.test"))
    assert captured is not None
    assert captured.source == "user_browser"
    assert captured.site_key == "jobs.example.test"
    assert captured.email == "synthetic@example.test"

    state.update({"screen": "sign_in", "blocker": "CAPTCHA challenge detected"})
    assert asyncio.run(driver.capture_browser_login("jobs.example.test")) is None








def test_credential_vault_raises_without_getpass_when_keyring_unavailable(tmp_path: Path) -> None:
    import infrastructure.credential_vault as vault_mod
    from infrastructure.credential_vault import KeyringEncryptedCredentialStore

    assert not hasattr(vault_mod, "getpass")

    class _BrokenKeyring:
        def get_password(self, service: str, username: str) -> str | None:
            raise RuntimeError("No keyring backend")

        def set_password(self, service: str, username: str, password: str) -> None:
            raise RuntimeError("No keyring backend")

    vault_path = tmp_path / "credentials" / "vault.enc"
    vault = KeyringEncryptedCredentialStore(vault_path, keyring_module=_BrokenKeyring())
    with pytest.raises(RuntimeError, match="keychain is unavailable"):
        vault.save(
            SiteCredential(
                site_key="jobs.example.test",
                email="synthetic@example.test",
                password="Synthetic-Passw0rd!",
            )
        )
    assert not vault_path.with_suffix(".salt").exists()

    vault_with_provider = KeyringEncryptedCredentialStore(
        vault_path,
        keyring_module=_BrokenKeyring(),
        passphrase_provider=lambda _: "test-passphrase",
    )
    vault_with_provider.save(
        SiteCredential(
            site_key="jobs.example.test",
            email="synthetic@example.test",
            password="Synthetic-Passw0rd!",
        )
    )
    loaded = vault_with_provider.get("jobs.example.test")
    assert loaded is not None and loaded.password == "Synthetic-Passw0rd!"


def test_stage_gmail_oauth_keys_json_and_ui_neutral_instructions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infrastructure.email_mcp_router import (
        MAX_GMAIL_OAUTH_JSON_BYTES,
        LocalEmailMcpProvisioner,
        stage_gmail_oauth_keys_json,
    )

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GMAIL_MCP_COMMAND", "npx -y @gongrzhe/server-gmail-autoauth-mcp")
    monkeypatch.delenv("GMAIL_OAUTH_PATH", raising=False)
    monkeypatch.delenv("GMAIL_CREDENTIALS_PATH", raising=False)

    # Rejects oversized payload (>64 KiB)
    oversized = json.dumps({"installed": {"client_id": "x" * (MAX_GMAIL_OAUTH_JSON_BYTES + 10)}})
    with pytest.raises(ValueError, match="exceeds"):
        stage_gmail_oauth_keys_json(oversized)

    # Rejects malformed JSON or missing installed/web object
    with pytest.raises(ValueError, match="Invalid Google OAuth JSON"):
        stage_gmail_oauth_keys_json("{not json")
    with pytest.raises(ValueError, match="installed"):
        stage_gmail_oauth_keys_json(json.dumps({"other": {}}))

    # Accepts valid web JSON and writes atomically 0o600 in 0o700 dir
    valid_web = json.dumps({"web": {"client_id": "cid-web", "client_secret": "sec-web"}})
    staged = stage_gmail_oauth_keys_json(valid_web)
    assert staged == tmp_path / ".gmail-mcp" / "gcp-oauth.keys.json"
    assert stat.S_IMODE(staged.stat().st_mode) == 0o600
    assert stat.S_IMODE(staged.parent.stat().st_mode) == 0o700
    assert json.loads(staged.read_text(encoding="utf-8"))["web"]["client_id"] == "cid-web"

    # Instructions are UI-neutral (no terminal "enter 'skip'" or raw .gmail-mcp path leak)
    provisioner = LocalEmailMcpProvisioner(gmail_oauth_path=tmp_path / "missing-oauth.json")
    unsupported = provisioner.inspect("alex@outlook.com")
    assert all("enter 'skip'" not in line.casefold() for line in unsupported.instructions)
    gmail_missing = provisioner.inspect("alex@gmail.com")
    assert all(str(tmp_path) not in line for line in gmail_missing.instructions)
    assert all("@gongrzhe/" not in line for line in gmail_missing.instructions)

