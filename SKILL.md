---
name: feishu-report
description: 提交或管理飞书日报、周报、月报等 OA 汇报。用户提到飞书汇报、日报、周报、月报、工作汇报、扫码登录获取会话、缓存模板、自动提交报告时使用。
---

## Overview

Use this skill when the user wants to submit a Feishu report through the private web API instead of filling the heavy browser form manually.

Runtime state is stored under the installed skill directory's `state/` folder, typically `~/.codex/skills/feishu-report/state/`. The CLI for this skill is:

```bash
/Library/Developer/CommandLineTools/usr/bin/python3 ~/.codex/skills/feishu-report/scripts/feishu_report.py
```

All commands print JSON. Read the JSON, summarize it in Chinese, and do not expose cookie or token values back to the user.

Use `tty: true` whenever a command may open a browser window for login.

## Workflow

### 1. Register a report rule

When the user gives a Feishu report detail URL or a bare `ruleId` for the first time, register it with a stable alias:

```bash
/Library/Developer/CommandLineTools/usr/bin/python3 ~/.codex/skills/feishu-report/scripts/feishu_report.py \
  register \
  --name <alias> \
  --url '<detail_url>'
```

Or:

```bash
/Library/Developer/CommandLineTools/usr/bin/python3 ~/.codex/skills/feishu-report/scripts/feishu_report.py \
  register \
  --name <alias> \
  --rule-id <rule_id>
```

If the user only gives a rule name and it is not registered yet, ask for the detail URL or `ruleId`.
If the user already gives a bare `ruleId`, `login` / `show-fields` / `submit` can use it directly even before registration.
If the user gives a detail URL or bare `ruleId` during `login` / `show-fields` / `submit`, use it directly and let the CLI remember it for future runs.

### 2. Capture login state and cache the template

To initialize or refresh a rule:

```bash
/Library/Developer/CommandLineTools/usr/bin/python3 ~/.codex/skills/feishu-report/scripts/feishu_report.py \
  login \
  --rule <alias_or_rule_id_or_detail_url>
```

This opens Chromium on the report detail page. Ask the user to log in. The command auto-saves:

- `storage-state.json`
- `cookie-header.txt`
- `template.json`

It exits after `GetUserRuleWriteView` succeeds.

### 3. Inspect field titles when needed

If the user does not already know the form fields, run:

```bash
/Library/Developer/CommandLineTools/usr/bin/python3 ~/.codex/skills/feishu-report/scripts/feishu_report.py \
  show-fields \
  --rule <alias_or_rule_id_or_detail_url> \
  --auto-login
```

### 4. Preview before submit

Before sending a report, default to preview-first behavior unless the user explicitly says to skip confirmation.

Create a temporary JSON file that maps field title to content, then run:

```bash
/Library/Developer/CommandLineTools/usr/bin/python3 ~/.codex/skills/feishu-report/scripts/feishu_report.py \
  preview \
  --rule <alias_or_rule_id_or_detail_url> \
  --fields-json <temp_json> \
  --auto-login
```

Show the generated report draft to the user field by field, then ask whether to submit it.

### 5. Submit a report

Only run submit after the user explicitly confirms.

Create a temporary JSON file that maps field title to content, then run:

```bash
/Library/Developer/CommandLineTools/usr/bin/python3 ~/.codex/skills/feishu-report/scripts/feishu_report.py \
  submit \
  --rule <alias_or_rule_id_or_detail_url> \
  --fields-json <temp_json> \
  --auto-login
```

Behavior:

- first run: no session exists, so it opens the browser for login
- later runs: it reuses cached session and cached template
- on auth failure: it opens the browser again, refreshes the template, and retries once

Prefer `preview --auto-login` followed by `submit --auto-login` for normal use. It matches the desired daily workflow.

### 6. No rule specified

If the user only says things like “帮我提交日报” and does not give an alias, `ruleId`, or detail URL:

1. Run `list-rules`
2. If there are previous rules, present the recent ones first
3. Ask the user which rule to use this time
4. If there are no saved rules, ask the user for either a detail URL or a bare `ruleId`

Do not guess the target rule from context when multiple saved rules exist.

## Commands

- `register --name <alias> (--url <detail_url> | --rule-id <rule_id>)`
- `list-rules`
- `status --rule <alias|rule_id|detail_url>`
- `login --rule <alias|rule_id|detail_url>`
- `show-fields --rule <alias|rule_id|detail_url> [--auto-login] [--refresh-template]`
- `preview --rule <alias|rule_id|detail_url> --fields-json <path> [--auto-login] [--refresh-template]`
- `submit --rule <alias|rule_id|detail_url> --fields-json <path> [--auto-login] [--refresh-template]`

## Examples

Use this skill for requests like:

- “帮我提交飞书日报”
- “先帮我生成日报草稿，我确认后再发”
- “把这个测试企业汇报地址注册进去”
- “帮我把这个 url 提交汇报：https://oa.feishu.cn/report/record/detail?...”
- “这个 ruleId 是 7620748337859939524，帮我提交流程跑起来”
- “飞书周报字段有哪些”
- “如果 session 过期就重新让我扫码登录”
