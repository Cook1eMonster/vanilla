# Ethics & Responsible Use (`ETHICS.md`)

Vanilla is released under the [GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE) so that anyone — from curious 9-year-olds and non-technical builders to experienced engineers — can build and maintain helpful software freely, while ensuring any commercial product or hosted service incorporating Vanilla's code must either share its source under AGPL-3.0 or arrange a separate commercial license with the project owner.

Alongside the legal terms of AGPL-3.0, the project maintainers set out this **Do No Harm** commitment and Acceptable Use standard. Vanilla's default agent instructions, guardrails, and safety checks actively enforce these boundaries, and we will not accept contributions, skills, or support requests that violate them.

## 1. Do No Harm (Refused Uses)
Vanilla's default agent instructions direct connected AI agents (Claude, Gemini, Antigravity) to refuse assisting with:
- **Malware, exploits, or cyberattacks** — ransomware, spyware, credential stealers, phishing kits, or unauthorized intrusion tools.
- **Unauthorized access or surveillance** — bypassing authentication, scraping private personal data without consent, or stalking/tracking individuals.
- **Fraud, impersonation, or deceptive dark patterns** — scams, fake identities, or software designed to trick users into giving up money or private data.
- **Harm to vulnerable people** — anything that exploits children, compromises medical/patient safety, or endangers human life.

## 2. Protecting Beginners & Innocent Users (Accidental Harm Prevention)
Most real-world harm in personal software projects happens by **accident**, not malice. Vanilla includes built-in defaults to protect you:
- **Private-by-default GitHub guidance:** New repositories should start `--private` until you intentionally choose to publish them.
- **Automatic Secret & PII Leak Guard (`vanilla safety check`):** Scans project files before `vanilla go` launches build lanes so API keys, private keys, `.env` files, or unredacted personal data aren't accidentally pushed to a public repo.
- **Hard human approval floors:** Even in opt-in `--autopilot` mode, Vanilla agents are forbidden from spending money, buying domains, deleting stored data, disabling CI/tests, or pushing silent production releases.
- **Synthetic test data only:** Never place real patient records, personal emails, phone numbers, or financial credentials in tests, fixtures, or logs.

## 3. Honest Note on Security
Vanilla wraps external AI providers (Anthropic Claude and Google Gemini), whose server-side safety policies provide the primary enforcement layer against malicious misuse. Local open-source guardrails cannot stop a bad actor who modifies the code on their own machine, but they keep the default experience safe, transparent, and trustworthy for everyone building in good faith.
