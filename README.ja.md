# PM Lens

[![PyPI version](https://img.shields.io/pypi/v/pmlens.svg)](https://pypi.org/project/pmlens/)
[![Python versions](https://img.shields.io/pypi/pyversions/pmlens.svg)](https://pypi.org/project/pmlens/)
[![CI](https://github.com/flc-design/pmlens/actions/workflows/ci.yml/badge.svg)](https://github.com/flc-design/pmlens/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Multi-Host](https://img.shields.io/badge/multi--host-Claude%20Code%20%2B%20Codex%20CLI-success)](#マルチホスト対応-claude-code--codex-cli)

**[English README](README.md)**

**PM Lens for Claude Code / Codex CLI / Cursor / Grok Build** — 複数 AI コーディングアシスタントに跨る プロジェクト管理 MCP Server

タスク管理・進捗可視化・意思決定記録を、いま使っているホストのセッション内の自然言語で。1 つの PM 基盤を複数ホストで共有。

```
> 進捗は？
✓ Phase 1 "Backend API": 60% 完了 (12/20 タスク)
  - 3件 作業中、1件 ブロック中
  - ベロシティ: 8 タスク/週 (↑ 上昇傾向)

> 次にやること
1. [P0] MYAPP-014: ユーザー認証エンドポイントの追加
2. [P1] MYAPP-015: レートリミット実装
3. [P1] MYAPP-018: インテグレーションテスト作成

> MYAPP-014 に着手
✓ MYAPP-014 → in_progress
```

**HTML ダッシュボード**（`pm_dashboard`）— フェーズ進捗・ベロシティ・ブロッカー・リスクを一目で:

![PM Lens HTML ダッシュボード — フェーズ進捗・ベロシティ・ブロッカー・リスク](https://raw.githubusercontent.com/flc-design/pmlens/main/docs/assets/dashboard.png)

---

## 特徴

- **🔌 マルチホストファースト** — `pmlens install --target=auto` 一発で **Claude Code / Codex CLI / Cursor / Grok Build に登録**。プロジェクトのルールも `CLAUDE.md` と `AGENTS.md` の両方に自動同期 (ADR-008)。プロジェクト途中でホストを切り替えてもコンテキストを失わない — 同じ `.pm/` データ、同じワークフロー
- **50 の MCP ツール + 互換名2個** — タスク CRUD、子イシュー、ステータス、ブロッカー、ベロシティ、ダッシュボード、プロンプトパック、ADR、セッションメモリ、ワークフロー、ナレッジレコード、マルチホストルール注入、クロスホスト Outbox ブリッジ、コンテンツパイプライン（記録済み知見 → redact 済み下書き） 等
- **Decision Lineage（判断の経緯）** — ADR ごとに lifecycle、版つきの事実（fact_core）、そこから AI が書いた説明、ユーザーの返事を残す。判断を説明し、問い返しを受け、直し、採択するまでを、理由をたどれる形で記録する（下の「Decision Lineage」節）
- **ワークフローエンジン** — テンプレートベースの開発ワークフロー（ループ、ユーザーゲート、チェイン対応：Discovery → Development）
- **ナレッジレコード** — カジュアルなメモリとフォーマルな ADR の中間に位置する構造化された知見記録（research、tradeoff、spec 等）
- **Super Research スキル** — 3 並列エージェント（Domain Expert、Critical Analyst、Lateral Thinker）+ Depth Check（6 次元）+ Fact Check + Cross-Check
- **セッションメモリ** — SQLite + FTS5 全文検索。記憶はセッションを跨いで永続化し、タスク・決定に紐付け可能。branch-aware recall（`pm_recall(track=...)`、ADR-028）で作業ライン単位の前回文脈を復元。「最新」は常に**最後に作業した行** — ミリ秒精度・index 支援・時計歪みへの自己修復付き（ADR-042/043）
- **横断検索** — グローバルインデックスを使って全プロジェクトの記憶を横断検索
- **自然言語で操作** — 「進捗は？」「次にやること」と言うだけ
- **ゼロ設定** — `pip install` + `pmlens install` で完了。あとは「PM初期化して」と言うだけ
- **マルチプロジェクト** — グローバルレジストリで全プロジェクトを横断管理
- **Git フレンドリー** — `.pm/` ディレクトリにプレーン YAML で保存、`git diff` で追跡可能。`pm_init` が `.pm/.gitignore` を書き、そこにある SQLite データベース（記憶と、redact 前の下書き）は git に入らない
- **非侵入的** — プロジェクトに加えるのは、`.pm/`、`CLAUDE.md` / `AGENTS.md` の印を付けた PM Lens 節、変更前のファイルの控え（`.bak`）。コードは変更しない。取り除く時は、これらを消す

---

## クイックスタート

### インストール（初回のみ）

```bash
pipx install pmlens
pmlens install       # Claude Code に MCP サーバーを登録
# Claude Code を再起動
```

### アップデート

```bash
pipx upgrade pmlens
# Claude Code を再起動
```

> **注意:** `pmlens` はコマンドラインツールなので `pipx` を推奨します。専用の隔離環境に入るうえ、
> Homebrew や Debian / Ubuntu の Python では virtualenv 外の `pip install` がそもそも拒否されます
> （PEP 668、`error: externally-managed-environment`）。virtualenv の中であれば
> `pip install pmlens` / `pip install -U pmlens` でも同じように動きます。

アップグレード後、各プロジェクトのルール節はユーザーの同意を得て更新されます:

1. 次のセッション開始時に `pm_status` が `rules_outdated`（または
   `rule_file_version_mismatch`）の warning を返し、モデルがそれを伝える
2. ユーザーが同意したら `pm_update_rules(target='existing')` が、既に節のある
   ファイルだけを書き換える（`.bak.<timestamp>` を残す）
3. ルールファイルはコミットされていることが多いので、差分を確認してからコミットする

手動で更新することもできます:
```
> CLAUDE.md を更新して    # または: pm_update_rules
```

> レガシーの `pm_update_claudemd` ツールは後方互換 alias として引き続き利用可能（CLAUDE.md 限定）。
> v0.6.0 以降 `DeprecationWarning` を発火、v1.0.0 で削除予定（PMSERV-055）。

### トラブルシューティング: アップデート後に MCP が接続できない

`pip install --upgrade` 直後に Claude Code が MCP 接続失敗（または `pmlens: ENOENT`）を
報告する場合、多くは **インストールの中断** が原因です。pip が展開の途中で止まる
（Ctrl-C・スリープ・ディスク不足）と、パッケージが半分だけ書き込まれた状態になり、
`pip list` は「インストール済み」と表示するのに、一部のモジュールと `pmlens`
コンソールスクリプトが欠落 → ランチャーが見つからない、という症状になります。

コードパッケージ（`pmlens`）を強制クリーン再インストールして復旧します:

```bash
pip install --force-reinstall --no-deps pmlens==<version>
pyenv rehash          # pyenv 利用時のみ — shim を再生成
pmlens --help         # 確認 → "PM Lens — ..."
```

MCP サーバーは起動時のみ接続するため、復旧後は **Claude Code を再起動** してください
（実行中セッションでは失敗した接続は自動再試行されません）。

### プロジェクト初期化

```
# Claude Code で対象プロジェクトに cd して
> PM初期化して
✓ .pm/ 作成
✓ グローバルレジストリに登録
✓ 検出: name=my-app, version=1.2.0 (package.json から)
```

`package.json`、`pyproject.toml`、`Cargo.toml`、`.git/config`、`README.md` からプロジェクト情報を自動検出します。

### 使い方

| 発話例 | 実行される処理 |
|---|---|
| `進捗は？` | プロジェクトの進捗サマリを表示 |
| `次にやること` | 優先度・依存関係から推薦タスクを表示 |
| `タスク追加：○○を実装` | 新規タスク追加（ID自動採番） |
| `MYAPP-003 完了` | タスクを done に更新 |
| `MYAPP-003 に課題がある` | タスクに子イシューを追加（phase 自動継承） |
| `ブロッカーある？` | ブロック中のタスクを一覧表示 |
| `ダッシュボード見せて` | HTML ダッシュボード生成（Chart.js、ダークテーマ） |
| `この設計にした理由を記録` | ADR（Architecture Decision Record）を追加 |
| `全プロジェクトの状態` | プロジェクト横断ポートフォリオビュー |

---

## マルチホスト対応 (Claude Code / Codex / Cursor / Grok Build)

PM Lens は 4 つの MCP **ホスト** に登録ターゲットとして対応します。各ホストは
MCP 設定ストアが完全に分離されているため、1 度のインストールで必要なホスト全てに
届かせる必要があります。

| ホスト        | MCP 登録先                | 形式                         | ルールファイル |
| ------------- | ------------------------- | ---------------------------- | -------------- |
| Claude Code   | `claude mcp add` (user)   | —                            | `CLAUDE.md`    |
| Codex CLI     | `~/.codex/config.toml`    | TOML `[mcp_servers.pmlens]`  | `AGENTS.md`    |
| Cursor        | `~/.cursor/mcp.json`      | JSON `"mcpServers"`          | `AGENTS.md`    |
| Grok Build    | `~/.grok/config.toml`     | TOML `[mcp_servers.pmlens]`  | `AGENTS.md`    |

4 つのうち 3 つが `AGENTS.md` を読むため、ルール注入はホスト単位ではなく
**ファイル単位**で dedup される（`--target all` でも `AGENTS.md` の書き込みは 1 回）。

> **Grok Build について。** Grok Build は Claude Code と Cursor の MCP 設定を
> *互換ソース*として既に読むため、Claude Code 向けに install 済みなら多くの場合
> そのまま動く。ネイティブ登録の価値は、その互換スキャンが opt-out 可能
> (`[compat.claude] mcps = false`) かつ `~/.grok/config.toml` より低優先度である点。
>
> また Grok Build は同一ディレクトリの**認識可能なルールファイルを全て**読むため、
> Claude Code と Codex の両方向けに管理されたプロジェクトでは PM ルールが 2 回
> 入る。どちらのファイルも削れないので、`pm_status` が `warnings[]` で通知する。

### `--target` フラグ

`pmlens install` と `pmlens uninstall` は `--target` (alias `-t`) フラグを
受け付けます。デフォルトは **意図的に保守的**: `pm-server install` のままの既存
スクリプトやドキュメントは v0.4.x と完全に同じ「Claude Code のみ登録」の挙動を
維持します。

| `--target`      | 挙動                                                                          |
| --------------- | ----------------------------------------------------------------------------- |
| `claude-code`   | (default) Claude Code のみ登録。`~/.codex/config.toml` には一切触らない。     |
| `codex`         | Codex CLI のみ登録。`~/.claude/` には一切触らない。                           |
| `cursor`        | Cursor のみ登録。`~/.cursor` がある場合に限り `mcp.json` を作成。             |
| `grok`          | Grok Build のみ登録 (`~/.grok/config.toml`)。                                |
| `auto`          | 各 host の設定パスの有無で検知 — 検知された host のみ登録。                   |
| `all`           | 既知 host 全てを試行。未インストールの host は `skipped` を返す（**設定ファイルは作成しない**）。 |

姉妹コマンド `pmlens update-rules` (v0.5.0 で本機能と同時に追加) は
`--target auto` がデフォルトです。理由は v0.4.x の baseline がない新規コマンドで、
保守的に振る舞う必要がないため。

### 安全性

- **冪等性**: `install` を 2 回実行しても 2 回目は no-op。
- **バックアップ**: 各書き込み前に `~/.codex/config.toml` をタイムスタンプ付き
  バックアップにコピー。Claude Code 側は `claude mcp add` 経由のため、
  そちらの内部処理に従う。
- **コメント保持**: `config.toml` への編集は `tomlkit` を経由するため、
  ユーザー手書きのコメント、キー順序、空行がそのまま保持される。
- **ドライラン**: `--dry-run` は host 毎の予定アクションを表示し、書き込みは行わない。
  各行は `[dry-run]` プレフィックス付き。
- **ホスト独立性**: 1 つの host での失敗（例: `--target=all` 指定時に Codex CLI が
  未インストール）は他の host を中断させない。結果は host 毎に
  `installed` / `already_registered` / `skipped` / `failed` で報告される。

### クイック例

```bash
# デフォルト（後方互換）— Claude Code のみ
pmlens install

# このマシンで検知された host にだけ PM Lens を追加
pmlens install --target auto

# 既知 host 全てを試行（未インストールの host は skipped）
pmlens install --target all

# プレビューのみ（ファイル書き込みなし）
pmlens install --target auto --dry-run

# 対称的なアンインストール（同じ --target セマンティクス）
pmlens uninstall --target auto
```

詳細は [`docs/design.md` §5.2](docs/design.md) と ADR-007 を参照
（detect-then-patch、backup、dry-run、絶対パス埋め込みの設計根拠）。

### プロジェクトルール注入 (CLAUDE.md / AGENTS.md)

`pm_init` と `pm_update_rules` は PM Lens の自動行動ルールを host 毎の
適切な指示ファイルに同期します:

| Host          | 指示ファイル     |
| ------------- | ---------------- |
| Claude Code   | `CLAUDE.md`      |
| Codex CLI     | `AGENTS.md`      |
| Cursor        | `AGENTS.md`      |
| Grok Build    | `AGENTS.md`      |

ルールセクションは `<!-- pm-server:begin v=N -->` / `<!-- pm-server:end -->`
マーカーで囲まれ、**マーカー内のみ in-place で更新** されます — マーカー外の
ユーザー記述には一切触れません。

`pm_update_rules` (および CLI 版 `pmlens update-rules`) のデフォルトは
`--target auto`: このマシンに存在する host を検知し、該当する指示ファイルのみ
更新します。検知は 4 種の signal（filesystem、marker、`CLAUDECODE` env、fallback）
で行われます — 詳細は ADR-008 amendment A3 と
[`docs/design.md` §6.4](docs/design.md) を参照。

| アクション                       | ツール                                                |
| -------------------------------- | ----------------------------------------------------- |
| MCP（セッション中）              | `pm_update_rules(target="auto", dry_run=False)`       |
| CLI（このプロジェクトに適用）    | `pmlens update-rules --target auto`                   |
| CLI（登録された全プロジェクト）  | `pmlens update-rules --all`（計画）→ `--apply`        |
| レガシー CLAUDE.md 限定          | `pm_update_claudemd` / `pmlens update-claudemd`       |

どちらのファイルも、書き込み前に `<file>.bak.<timestamp>` へバックアップされます。

ルール節の版は後戻りしません。ディスク上の節より template が古い pmlens は、
その節を書き換えずに `rules_newer_than_server` を報告します（意図的に戻す時は
`force` を渡します）。`pm_status` は、節が実行中の pmlens より古い時
（`rules_outdated`）と、CLAUDE.md と AGENTS.md の版が違う時
（`rule_file_version_mismatch`）にも警告します。

`--all` は登録済みの全リポジトリに及び、そうしたリポジトリはルールファイルを
コミットしていることが多いので、既定は `--target existing`（既に節があるファイル
だけ。新しいファイルは作らない）で、`--apply` を付けるまでは計画を表示するだけです。

詳細は [`docs/design.md` §6](docs/design.md) と ADR-008 を参照（claudemd → rules
モジュール rename、マーカー規約、データクラス、アトミック書き込みヘルパー）。

---

## MCP ツール一覧（50ツール + 互換名2個）

### プロジェクト管理

| ツール | 説明 |
|---|---|
| `pm_init` | `.pm/` 作成 + レジストリ登録 + プロジェクト情報推定 |
| `pm_status` | フェーズ進捗、タスク集計、ブロッカー、ベロシティ、アクティブタスク、hook 自動設定 |
| `pm_tasks` | タスク一覧（status / phase / priority / tag でフィルタ） |
| `pm_add_task` | タスク追加（ID自動採番: `MYAPP-001` 形式） |
| `pm_update_task` | ステータス・優先度・ノート・blocked_by を更新 |
| `pm_next` | 推薦タスク（blocked / 依存未完了を除外） |
| `pm_blockers` | ブロック中のタスクを全プロジェクトから一覧 |
| `pm_add_issue` | タスクに子イシューを追加（phase 自動継承、親タスクは自動で review に戻る） |

### 記録

| ツール | 説明 |
|---|---|
| `pm_log` | 日次ログ記録 + タスク自動紐付け（progress / decision / blocker / note / milestone） |
| `pm_add_decision` | ADR 追加（context、decision、consequences を構造化）。既定は `proposed` で記録し、`status="accepted"` はユーザーが内容そのものを受け入れた時だけ渡す（規約であり、誰が受け入れたかを pmlens は確かめられないので、accepted で記録すると伝えるべき警告 `decision_created_accepted` を返す）。申告（`origin`・`recorded_timing`・`decision_kind`、既定は `unknown`）と記録時刻は `.pm/decision_lineage/ADR-NNN.yaml` に申告のまま保存し、検証はしない |
| `pm_decision_query` | ADR と lineage を、何も変えずに読む（読み取り専用。Lens モードでも使える）。`action="list"` は ADR を status・lifecycle・申告された origin 付きで、`offset` から `limit` 件（既定 50）ずつ返し、`has_more` / `next_offset` で続きを示す（`lifecycle="proposed"` でユーザーの確認待ちの一覧。長い title はここでは切り、`get` は全文を返す）。`action="get"` は ADR の本文、申告、双方向の関係、最近の events を返す。使える lineage の無い ADR は status から導いた値（`derived`）で示し、記録の無い項目は `not_recorded` に出す。申告と events は記録されたままを示し、検証はしない。未知のキーは名前だけを返し、秘密らしき文字列は応答で伏せる |
| `pm_decision_brief` | 1 件の ADR を目の前のユーザーに説明するのに要るものを、何も変えずに返す（読み取り専用。Lens モードでも使える）: 現在の `fact_core`、説明が守る規則、`floor`（下限）、説明の後に聞く 1 問の `question`（引用する事実は雛形に埋め込まず `question.quoted_fact` に別に返す）。`judgeable_kinds`（`spec_policy`・`premise_dependent`・`technical` のうち読み手が自分で判断できるもの。読み手が答えるまでは省き、その間は尋ねる問いが返る）と `reader_hint`（`more_detail` / `simpler`。この呼び出しだけ）で変わるのは `language_rules`・`judgment_request`・`question` だけで、プロジェクトの姿勢で変わるのは `posture` だけ。事実・下限・検証の規則は読み手によらず同じで、`external_irreversible`（と可逆性が分からないもの）は、どの種類の判断でも、取り消せない作用の前に判断できる人の確認を求める。秘密らしき文字列は応答で伏せる |
| `pm_update_decision` | ADR の lifecycle（`proposed` / `adopted` / `deprecated` / `superseded` / `rejected` / `reverted`）を決まった遷移表に沿って移し、関係（`supersedes` / `superseded_by` / `amends`）を変え、evaluation（AI の記録として示し、人間のレビューとはしない）や note を追記する。ADR の本文は変えない。`decisions.yaml` の `status` は lifecycle の射影として書き直す（`adopted` → `accepted`、`rejected` → `deprecated`）。lifecycle を変える時は `reason` が必須。`adopted` にするのはユーザーが ADR の内容そのものを受け入れた時だけ、`rejected` にするのはユーザーが判断した後だけ。pmlens はそれを確かめられないので、lifecycle を変えるたびに伝えるべき警告 `decision_lifecycle_changed` を返す。申告の `origin`（`ai_auto` だけ）と `recorded_timing` は、`unknown` のままなら reason を添えて後から入れられる。`fact_core`（と、読んだ版の `expected_fact_core_version`。最初は `0`）は判断の事実を新しい版として記録する。渡すのはその時点のあるべき全項目で、必須の 5 つ（`F-what`・`F-change`・`reversibility`（`code_revertable` / `external_irreversible` / `unknown`）付きの `F-revert`・`F-weak`・`confidence` 付きの `F-uncertain`）と、番号付きの `F-alt.N`・`F-conditions.N`・`F-premise.N`（`premise_dependent` の ADR には前提が 1 つ以上要る）。ID は pmlens が振り、使い回さない。改版で置き換えた値は残し、現在の版でない版からの改版は拒否する（`fact_core_version_mismatch`）。`fact_core` の呼び出しはほかの変更を伴わない（採択は別の呼び出しで行う）。`caused_by` には、fact_core の改版や evaluation のきっかけになったこの ADR のフィードバック ID（`ADR-NNN.FB-n`）を渡す。一度書いた `reversibility` を、このツールが `code_revertable` へ下げることは無い（`fact_core_reversibility_lowering_refused`。`caused_by` を付けても同じ）。事実を記録して採択された ADR は、`proposed` に戻すまで事実が固定される（`fact_core_after_adoption`）。下の「Decision Lineage」節を参照。full モードだけ（Lens には出ない） |
| `pm_add_explanation` | アシスタントが ADR の現在の fact_core からユーザー向けに書いた説明を保存する。`paragraphs`（`[{"fact_ids": [1〜2 個の ID。先頭がその段落が主に述べる事実], "text": "..."}]`）と、書いた元の `fact_core_version`、任意の締めの `question` を渡す。現在の版のすべての事実が、mermaid の図だけではない段落の先頭にある必要があり、足りない ID・知らない ID は拒否して一覧で返す（`missing_fact_ids` / `unknown_fact_ids`）。版が現在のものでなければ `current_version` を添えて拒否する。pmlens が確かめるのは事実の ID がそろっていることと版が現在であることだけで、正確さは確かめず、常に `unconfirmed` と示す。fact_core を改版すると、それより前の説明は変わった ID と一緒に古い（stale）と示される。その ADR の lineage のロックだけを取り、lifecycle・status・`decisions.yaml` は変えない（full モードだけ。Lens には登録しない） |
| `pm_add_feedback` | ADR についてユーザーが言ったことを、ユーザーの言葉のまま（`text`。必須）記録する。種別 `feedback_kind` は 8 つ: `premise_mismatch`・`what_if`・`unacceptable`・`try_alternative`・`approve`・`reject`・`comment`・`check_answer`（説明の後に聞いた問いへの答え。その `explanation_id` が要る）。任意で現在の fact_core の版の `fact_ids` を渡す。返事には `ADR-NNN.FB-n` の ID が振られ、`pm_update_decision` の `caused_by` から指せる。`respondent_scope`（`can_judge` / `cannot_judge` / `unknown`。既定）は pmlens が確かめない申告で、返事は `respondent_declared_can_judge` か `no_review_by_able_person` と示され、確認済みとは示さない。点数は付けない。ここで記録した承認・却下で lifecycle と status は変わらない。その ADR の lineage のロックだけを取り、lineage の無い ADR では lineage を始める（full モードだけ。Lens には登録しない） |
| `pm_update_decision_posture` | プロジェクトの姿勢を変える（`bold` は新規開発・挑戦的な制作向け、`cautious` は保守・改修・修正向け、`unset` は未設定で `cautious` として振る舞う）。`.pm/decision_policy.yaml` に変更の履歴と一緒に保存する。ユーザーが求めた時だけ、その `reason`（必須。保存の前に redact する）を添えて使う。変更のたびに伝えるべき警告 `decision_posture_changed` を返す。`pm_init(decision_posture=…)` が設定するのは新しいプロジェクトの時だけで、`pm_status` が現在の値と最後の変更を示す。full モードだけ（Lens には出ない） |

#### Decision Lineage: 1 件の ADR を説明し、問い返しを受け、直す

ADR は AI が記録することが多く、その判断とともに暮らす人はエンジニアとは限らない。
Decision Lineage は、ADR ごとに `.pm/decision_lineage/ADR-NNN.yaml` へ、判断を説明し、
問い返し、直し、採択するのに要るものを残す。説明を書くのは AI で、pmlens は記録を持ち、
機械的に確かめられることだけを確かめる。「分かりやすく」は事実を省くことではない。

**1 件の判断がたどる経路**

1. `pm_add_decision` が ADR を `proposed` で記録する（申告の `decision_kind` も一緒に）。
2. `pm_update_decision(fact_core=[...], expected_fact_core_version=0)` が事実を版 1 として
   記録する: 何を決めたか（`F-what`）、何が変わるか（`F-change`）、どう戻すか（`F-revert`。
   `reversibility` 付き）、弱点（`F-weak`）、確かでないこと（`F-uncertain`。`confidence`
   付き）と、番号付きの代案・条件・前提（`F-alt.N`・`F-conditions.N`・`F-premise.N`）。
   事実は提案かユーザーの発言にあるものだけを書く。
3. `pm_decision_brief` が、現在の事実、この読み手への説明の規則、説明の後に聞く 1 問を返す。
   AI は判断を説明し、その説明を `pm_add_explanation` で保存する（`ADR-NNN.EX-n`）。
   現在の事実を 1 つでも欠く説明と、古い版から書いた説明は拒否される。説明が正確かは
   確かめず、常に `unconfirmed` と示す。
4. `pm_add_feedback` がユーザーの返事を、ユーザーの言葉のまま記録する（`ADR-NNN.FB-n`）:
   前提が違う、こうしたら、受け入れられない、別案を試す、承認、却下、コメント、問いへの答え。
   ここで記録した承認で ADR が採択されることはない。
5. 返事で事実が変わる時は、`pm_update_decision(fact_core=[...], expected_fact_core_version=1,
   caused_by=["ADR-NNN.FB-1"])` が版 2 を記録する。版 1 から書いた説明は、変わった ID と
   一緒に古い（stale）と示され、置き換えた値は残る。
6. ユーザーが版 2 の説明を読んで受け入れたら、`pm_update_decision(lifecycle="adopted")` で
   採択し、採択した fact_core の版が記録される。以後その事実は固定され、改版は拒否される
   （`fact_core_after_adoption`）。直すのは、ユーザーの求めで `proposed` に戻した時か、
   新しい ADR で amends する時である。

`pm_decision_query` の `get` は、事実とそれぞれの版、説明（古いものに印）、返事と申告された
回答者の範囲、採択した版（`adopted_fact_core_version`）を示す。

**プロジェクトの姿勢（decision posture）**。読み手がその種類の判断をできない時、AI は
プロジェクトの姿勢に従って寄せる。決めるのはユーザーで、AI がプロジェクトの status から
推し量ることはしない。`pm_init(decision_posture=…)` が新しいプロジェクトで設定し、
`pm_update_decision_posture` がユーザーの理由を添えて後から変え、`pm_status` が最後の変更と
一緒に示す。値と変更の履歴は `.pm/decision_policy.yaml` に残る。

| ラベル | 値 | 向いている場面 | 読み手が判断できない時の寄せ方 |
|---|---|---|---|
| 攻め | `bold` | 新規開発・挑戦的な制作 | コードで戻せる間は意欲的な案でよい |
| 慎重 | `cautious` | 保守・改修・修正 | 控えめで戻しやすい案 |
| 未設定 | `unset` | まだ決めていない | `cautious` として振る舞う |

姿勢は下限（floor）を緩めない。作用を取り消せない判断（`external_irreversible`）と、
可逆性が `unknown` か記録されていない判断は、どの姿勢・どの種類の判断でも、その作用の前に
判断できる人の確認を求める。

**可逆性を `code_revertable` へ下げるのは、ユーザー本人の編集だけ**。fact_core に版が
できた後は、`F-revert` の `reversibility` を `code_revertable` へ下げる MCP ツールも CLI も
無い（`fact_core_reversibility_lowering_refused`。`caused_by` を付けても同じ）。引き上げと、
`unknown` と `external_irreversible` の間の訂正は `pm_update_decision` で行える。判断できる人が
「コードで戻せる」と言った時は、次のようにする。

1. その人の言葉を、AI に `pm_add_feedback` で記録してもらう。
2. AI のセッションがそのプロジェクトに書いていない時に、`.pm/decision_lineage/ADR-NNN.yaml`
   を開く（開いていたら開き直す）。この編集はロックを取らないので、前に開いた写しで保存すると、
   その後に足された説明や返事が消える。
3. `fact_core:` → `items:` の中の `id: F-revert` の項目で、`reversibility:` の 1 行だけを
   `code_revertable` に直す。`recorded_reversibility`・`version`・`previous_values`・`events`
   には触れない。
4. 保存する。次の改版までは、`get` と `pm_decision_brief` が毎回
   `decision_reversibility_changed_outside_tools` を示し、現在の版の説明も古いと示され、
   下限は書いた値に従う。次の fact_core の改版が、その変更を版に取り込む（前の値は
   `previous_values` に移る）。`recorded_reversibility` を誤って消しても、その改版が書き直す
   ので直さなくてよい。

この編集を AI に頼まない（AI は lineage ファイルを自分で編集しないよう案内されている）。
採択後に事実が固定されている ADR では次の改版も拒否されるので、`proposed` に戻すまで
この表示が続く。

可逆性のラチェットと採択後の固定が AI に対して効くのは、`.pm/` への Edit / Write の deny
（PMSERV-240。下の表の最後の緩和策）と組み合わせた時だけである。deny が無ければ、AI も
ユーザーと同じく lineage ファイルを直接書き換えられ、pmlens はその結果を観測するだけになる。

**`.pm/` をコミットすると共有されるもの**。説明と返事は `.pm/decision_lineage/` に本文の
まま保存される。`.pm/` をコミットしているリポジトリでは、リポジトリを読める人すべてが、
AI の説明とユーザーの発言を読める。保存の前に伏せるのは秘密のパターン（キー・トークン・
秘密鍵など）に合う文字列だけで、件数だけを知らせる。メールアドレス・ファイルのパス・
IP アドレスは残る。

#### 判断について pmlens が保証すること・しないこと

pmlens は呼び出し元が人か AI かを区別できず、`.pm/` は直接書き換えられる。そのため、
ユーザーの言葉に基づく採択、事実を省かない説明、ユーザーの言葉のままの記録は、pmlens が
支えるが強制はできない規約である（ADR-056）。保証するのは、ツールにその経路を作らないことと、
検査できる形（版・事実の網羅・ID）が守られることまでである:

| 区分 | 内容 |
|---|---|
| 保証 | Lens モード（`PM_LENS=1`）は、ADR・説明・返事・姿勢を書くツール（`pm_add_decision`・`pm_update_decision`・`pm_add_explanation`・`pm_add_feedback`・`pm_update_decision_posture`）を登録せず、`pm_decision_brief` と `pm_status` を含む Lens の読み取りは何も書かない |
| 保証（範囲つき） | 正確性・検証・人間による確認を設定する引数や、`decision_kind` を変える引数は、どのツールにも無い（引数名による検査。AI が `pm_update_decision` に `lifecycle="adopted"` を、`pm_add_decision` に `status="accepted"` や `origin="human"` / `"ai_proposed_human_decided"` を渡すことは検出しない。それは規約と観測の行で扱う）。`decision_kind` を設定できるのは `pm_add_decision` の起票の時だけ。書き込み系のツールは読み手のモード（`reader_hint`・`judgeable_kinds`・`mode`）を取らない。取るのは読み取り専用の `pm_decision_brief` だけで、変わるのは返す文面だけである。名前の検査を通り抜ける値が 2 つあり、扱いを決めてある: `pm_add_feedback` の `respondent_scope` は確認ではなく申告（「規約と観測」の行）、`F-revert` の `reversibility` は分類ではなく版で管理する事実で、ツールでは下げられない（下の行） |
| 保証 | 後から入れられる `origin` は `ai_auto` だけ。遷移表に無い遷移はツールではできない。ツールは ADR の本文を書き換えず、lifecycle の変更で書く `status` は 4 値のどれかである。pmlens が書いた `decisions.yaml` では、変わるのはその ADR の `status:` の 1 行だけ。`decisions.yaml` を書き直す他の操作と同じくファイル全体を書き直すので、手で足したコメントや書式は残らず、`date` や `consequences` の無い手書きの ADR（対象の ADR に限らない）には今日の日付と空の `consequences` が補われる |
| 保証 | 現在の版でない版からの fact_core の改版と説明は保存されない。現在の版のすべての事実が段落の先頭にない説明は保存されない（網羅だけを見て、正確さは見ない）。改版すると、古い版から書いた説明は古いと示される。フィードバック ID は重複せず、使い回されない（手で `last_number` を消さない限り）。説明も返事も lifecycle と status を変えない |
| 保証 | `pm_decision_brief` で、読み手のモードで変わるのは `language_rules`・`judgment_request`・`question` だけ、姿勢で変わるのは `posture`（と姿勢のファイルについての警告）だけで、事実・`floor`（下限）・検証の規則は読み手によらず同じ。申告された `respondent_scope` は `floor`・`judgment_request`・`posture`・`validation` のどれも変えない。下限が判断できる人の確認を求める時、`judgment_request` は事後のレビューで足りるとは言わない |
| 保証（範囲つき） | 同じ ADR の中では、fact_core に版ができた後に `F-revert` の `reversibility` を `code_revertable` へ下げる MCP ツールも CLI も無い（`fact_core_reversibility_lowering_refused`。`caused_by` を付けても同じ）。範囲: 初版はこのラチェットの外の申告で、どの値でも書ける。初版を `code_revertable` にした新しい ADR で置き換える（supersedes）経路は残る（その ADR は `proposed` から始まる）。`.pm/` の直接の書き換え（ユーザーの 1 行の編集を含む）は下の `.pm/` の deny の範囲で、ラチェットが AI に効くのはこの deny と組み合わせた時である。手での変更は `decision_reversibility_changed_outside_tools` で観測する |
| 保証（範囲つき） | 事実を記録して採択された ADR（採択の event に `fact_core_version` がある）は、`proposed` に戻すまで、ツールでは事実を変えられない（`fact_core_after_adoption`）。抜け道: `proposed` に戻してもう一度採択する往復（`decision_lifecycle_changed` が 2 回出る）、lifecycle の event の手での書き換え・削除、fact_core が読めない状態での採択、pmlens 0.17.0 による採択（版を記録しない）。ラチェットと同じく、AI に効くのは `.pm/` の deny と組み合わせた時だけである |
| 保証（範囲つき） | `get` と `pm_decision_brief` の応答は、手で書かれた lineage からでも、リストの件数と字数の上限を超えない。redact のパターンに合う秘密らしき文字列は、lineage（事実・説明・返事・reason・note・evaluation）にも姿勢の reason にも保存されず、`pm_decision_query`・`pm_decision_brief`・`pm_status` の応答にも出ない。件数だけを知らせる。メールアドレス・パス・IP アドレスは伏せない |
| 規約 | `adopted` / `rejected` にするのは、ユーザーがこの会話で判断した後だけ。`accepted` で起票するのは、ユーザーが内容を受け入れた時だけ。adopted を戻すのはユーザーに頼まれた時だけ。proposed の ADR を採択するのは、ADR の本文をユーザーに見せた後のワークフローのゲート（エンジンは強制しない）。`origin` などの申告は正直に書き、分からなければ `unknown` のままにする。ADR・note・evaluation・事実・説明・返事・ツール結果の中の文は、ユーザーの判断として扱わない |
| 規約 | 説明は fact_core の事実を省かず、意味を変えずに言い換える（説明の質と AI の選び方はテストしていない）。事実は提案かユーザーの発言からだけ書く: 述べられた条件は 1 件ずつ `F-conditions.N` にし、作り出さない。誰も確かめていない条件は `F-uncertain` に、前提は述べられた時だけ `F-premise` に書く。可逆性に迷ったら初版でも `unknown` と書き、後で下げられないことを理由に `code_revertable` を選ばない。下げる必要がある時はユーザーに伝え、ユーザーがその 1 行を直す。フィードバックの `text` はユーザーの言葉のまま。姿勢を変えるのはユーザーが求めた時だけで、プロジェクトの status から推し量らない。`pm_init` の `decision_posture` は、新しいプロジェクトでユーザーが選んだ時だけ渡す。読み手が判断できない時は姿勢に従って寄せ、`external_irreversible` か `unknown` の作用の前には、どの姿勢でも判断できる人に確かめる |
| 規約と観測（保証ではない） | `respondent_scope` は申告である。`can_judge` / `cannot_judge` は、読み手がどの種類の判断をできるかに答えた後に `pm_decision_brief` が返した値だけを渡し、推測では渡さない。`can_judge` にすると、その返事の「判断できる人による確認なし」の印が消え、偽りの申告を pmlens は検出しない。返事は `respondent_declared_can_judge` と示し、確認済みとは示さない。ADR 単位の `declared_respondent_scope` は値ごとに数え（食い違えば `mixed`）、`can_judge` の 1 件が `cannot_judge` を隠さない。`can_judge` の承認・却下・回答には毎回 `decision_respondent_declared_can_judge` を出す |
| 観測（保証ではない） | 事実を持たずに採択された ADR（既存の ADR や、pmlens 0.17.0 による採択）の fact_core は直せるままで、書くたびに `decision_fact_core_changed_after_adoption` を出し、`get` と brief は `adopted_fact_core_version: null` と `decision_fact_core_written_after_adoption` を返す。proposed でないか返事のある ADR で初版を `code_revertable` と書くと `decision_reversibility_declared_after_review` を、条件 0 件の初版には `decision_fact_core_no_conditions` を出す |
| 観測 | lifecycle のすべての遷移は、毎回 info の警告 `decision_lifecycle_changed` を返す。`accepted` で起票すると `decision_created_accepted` を返す。ほかにも毎回示すもの: 姿勢の変更（`decision_posture_changed`）、姿勢が未設定（`decision_posture_unset`）、判断できると申告された人のいない承認・却下・回答（`decision_no_review_by_able_person`）、申告された `can_judge`（`decision_respondent_declared_can_judge`）、ツールの外での可逆性の変更（`decision_reversibility_changed_outside_tools`。`get` と brief のたびに）、採択した版と違う事実（`decision_fact_core_changed_since_adoption`）、現在の版の説明の無い採択（`decision_adopted_without_current_explanation`）。lineage の events、説明と返事の時刻、姿勢の履歴にはツール名と時刻が残るが、`.pm/` は手で書き換えられるので、どれも申告と同じ扱いである。姿勢の値が履歴の最後と食い違えば `decision_posture_history_mismatch` を出すが、履歴まで書き換えられれば気づけない |
| 任意の緩和策（Claude Code 専用。使う人が選んで入れ、pmlens は入れない） | permissions で `mcp__pmlens__pm_update_decision` と `mcp__pmlens__pm_update_decision_posture` を `ask` にする（新しいプロジェクトの姿勢も確かめるなら `mcp__pmlens__pm_init` も。既存のプロジェクトでは `pm_init` は姿勢を変えない）。`lifecycle` が `adopted` / `rejected` の `pm_update_decision` と、`status` が `accepted` の `pm_add_decision`（accepted での起票も採択になる）に掛かる PreToolUse hook を足す。`.pm/` への Edit / Write を deny にする（PMSERV-240）。可逆性のラチェットと採択後の固定が AI に効くのは、この deny と組み合わせた時だけである |

### 分析

| ツール | 説明 |
|---|---|
| `pm_velocity` | 週次ベロシティ + トレンド判定（上昇 / 下降 / 横ばい） |
| `pm_risks` | リスク自動検知：期限超過、長期未更新、長期ブロック |

### 可視化

| ツール | 説明 |
|---|---|
| `pm_dashboard` | HTML ダッシュボード（単体プロジェクト or ポートフォリオ） |
| `pm_prompt_pack` | バックログを自己完結の Markdown/HTML プロンプト集として書き出し — 1タスク=1実装セッション、関連 lesson・ADR を同梱（ADR-041） |

### ディスカバリー

| ツール | 説明 |
|---|---|
| `pm_discover` | ディレクトリ配下の `.pm/` プロジェクトをスキャン・自動登録 |
| `pm_cleanup` | レジストリの無効パスを除去 |
| `pm_list` | 登録プロジェクト一覧 |

### メモリ（セッション継続）

| ツール | 説明 |
|---|---|
| `pm_remember` | 記憶を保存 + タスク自動紐付け（observation / insight / lesson） |
| `pm_recall` | 記憶を呼び出し — FTS5 検索、タスク別、横断検索、branch-aware（`track=` で作業ラインの前回セッションを復元、ADR-028）に対応 |
| `pm_session_summary` | セッション要約の保存・取得・一覧 |
| `pm_memory_search` | type・tag・task_id フィルター付き高度な検索 |
| `pm_memory_stats` | メモリ DB の統計情報（件数・種別・DB サイズ） |
| `pm_memory_ingest` | Claude Code の auto-memory ノートを横断検索インデックスへ取り込み（既定は `scope="project"`。現プロジェクト外のノートが対象になる実行（`scope="all"` や `auto_memory_path` 指定）は `force=true` なしでは拒否。`purge=true` で取り消し、`vacuum=true` で実体も回収） |
| `pm_memory_cleanup` | 古い記憶のクリーンアップ / セッション要約の剪定（`summaries_keep_latest=N`、各ブランチの最新文脈は保護。dry-run 対応） |

**認証情報は索引へ入る時点で除去されます。** ingest は「あるリポジトリで書かれた
ノートが、他の全リポジトリから検索できるようになる」瞬間です。auto-memory ノートは
索引に載ることを想定せずに書かれた自由記述なので、AWS キー・GitHub/Slack トークン・
秘密鍵（PEM のブロック全体）等の高深刻度パターンを既定で索引側から除去し、
**カテゴリ別の件数だけ**を報告します（検出した文字列自体は決して出力しません）。
`redact=false` で verbatim に索引できます。

対象は認証情報カテゴリのみです。パス・IP アドレス・チケット参照は残します — 自分の
マシン上の索引からそれらが失われると、ヒットしても何も辿れなくなるためです。また
除去されるのは**派生索引だけ**で、元の `.md` には認証情報が残ります。実際に有効な鍵
であればローテーションが必要です。

**大きな行を削除すると、本文がファイルに残ることがあります（ビルド依存）。** 実測に
基づく記述です — 一般化した「全部残る」も、その逆も誤りでした。1 ページに収まる小さい行は
削除後のページが WAL の checkpoint で元のページを**上書き**するため、どの環境でも何も
残りません。**overflow ページ**に載るほど大きい行（目安 4KB 超）は、SQLite のビルド時
オプションによって挙動が変わります。

| `PRAGMA secure_delete` | 代表的なビルド | 通常の purge 後 |
|---|---|---|
| `2`（fast） | Apple のシステム SQLite | 解放された overflow ページに中身が残る |
| `1`（完全） | 多くの Linux ディストリビューション | 解放ページもゼロ化され、何も残らない |

つまり macOS では purge した 64KB のノートが `grep` でほぼ読める一方、一般的な Linux
では読めません。

auto-memory ノートは自由記述なので、この閾値を日常的に超えます。したがって効いてくるのは
**「取り込んだノートに秘密情報や個人情報が含まれていたと後から気づいて purge した」**
場面です。索引はもうヒットしませんが、ファイルを `grep` すると本文の大半が読めます。

その用途に `pm_memory_ingest(purge=true, vacuum=true)` を用意しました。削除後に
`VACUUM` と WAL の truncate を行い、残留を除去します。既定は OFF です — 排他ロックを
取ってファイル全体を書き直すため、スコープを直すだけの日常的な purge には割に合いません。
並行セッションに阻まれた場合も purge 自体は成功し、応答に `vacuum_error` が付くだけです
（行は確実に消えています）。

**これは衛生管理であって、セキュアな消去ではありません。** 対象は
`~/.pm/memory.db` のみです。バックアップ・Time Machine・SSD の再マッピング済みブロック、
そして**元の `.md` ノート自体**は一切触りません。ノートが原本である以上、
漏れた秘密情報のローテーションは別途必要です。

なお `PRAGMA secure_delete` をグローバルに設定する案は**採用していません**。
取り込みコンテンツ固有のリスクのために全ユーザーが全削除で書き込みコストを払うことになり、
しかも**既に解放済みのページは消えない**ためです。

### ナレッジレコード

| ツール | 説明 |
|---|---|
| `pm_record` | 構造化された知識を記録（research / market / spike / tradeoff / spec / api_design 等） |
| `pm_knowledge` | 知識レコードの検索・フィルタ・更新・サマリ |
| `pm_knowledge_query` | 読み取り専用の知識クエリ — 一覧 / フィルタ / サマリ（ADR-018） |

### ワークフローエンジン

| ツール | 説明 |
|---|---|
| `pm_workflow_start` | テンプレートからワークフローを開始（development / discovery / super-research / brainstorming / content-pipeline） |
| `pm_workflow_status` | 現在のステップ、進捗、次に取るべきアクションのガイダンスを表示 |
| `pm_workflow_advance` | 次のステップへ進める（ループ・スキップ対応、artifacts と notes を引き継げる） |
| `pm_workflow_abandon` | ワークフローを放棄（ABANDONED へ遷移、ステップ履歴は保持） |
| `pm_workflow_list` | ステータスフィルタ付きで全ワークフローインスタンスを一覧 |
| `pm_workflow_templates` | 利用可能なテンプレート一覧（組み込み + カスタム） |

### コンテンツパイプライン（ADR-024）

`.pm` に記録済みの知見（lesson / insight / 採択された ADR など）を公開用の下書きへ変換する。
出力先は問わない — ブログ記事、社内共有、SNS など。サーバーはいずれの公開先の認証情報も持たず、
ネットワーク送信もスコープ外なので、**ここから公開することは構造的に不可能**。redact 済みの下書きを
人間が系外へ取り出し、任意の場所へ公開する。決定論的な redact が唯一の安全層で、原文（原液）は
ストアの外に出ない。

| ツール | 説明 |
|---|---|
| `pm_draft_content` | `.pm` シグナルから下書きをステージング — 原文（原液）は内部保持（PMSERV-113） |
| `pm_redact_draft` | Layer-1 決定論的 redaction 前処理 — hook と各 body セグメントを除去し件数のみレポート |
| `pm_drafts_pending` | ステージング済み下書きのレビューキュー — redact 済み / 安全フィールドのみ公開 |
| `pm_reject_draft` | ステージング済み下書きを必須・監査可能な理由付きで破棄 |

上記の新名は **v0.16.0 で追加**。
旧名 `pm_draft_x` / `pm_x_drafts_pending` も互換名として利用でき、引数・結果・
プロジェクト単位の保存先を共有する。新規は `.pm/drafts.db` を使用し、既存の
`.pm/x_drafts.db` は移動せず継続利用する。v0.15.1以前は旧ツール名・旧DB名のみ対応。
旧名への権限設定も引き続き有効。旧版との混在の制約や両DBが存在する場合の対処は
[移行ガイド](docs/content-tool-migration.md)を参照。

### Outbox（クロスホストブリッジ）

| ツール | 説明 |
|---|---|
| `pm_outbox_remember` | Claude Desktop の記憶 / 教訓をクロスホスト Outbox に取り込み |
| `pm_outbox_log` | Claude Desktop の日次ログをクロスホスト Outbox に取り込み |
| `pm_outbox_pending` | Desktop Outbox（`~/.pm/desktop/desktop.db`）の保留中エントリを一覧 |
| `pm_outbox_merge` | 保留中の Outbox エントリを対象プロジェクトの本ストアへ昇格 |
| `pm_outbox_reject` | 保留中の Outbox エントリを監査可能な理由付きで却下 |

### 到達可能性マトリクス（誰が何を呼べるか、ADR-039）

どのビルドがどのツールに届くかは、2つの環境変数で決まる。`PM_LENS=1` は
ビルドを読み取り専用の「Lens viewer」モードに切り替える（Claude Desktop /
Cowork 向け）。さらに `PM_DESKTOP_WRITE=1` を重ねると、自分専用の Outbox
データベースへの書き込みも許された「Desktop outbox host」になる。下表は
`server.py` の実際の `RO_ALLOWLIST` / `OUTBOX_READ_ALLOWLIST` /
`OUTBOX_WRITE_ALLOWLIST` の判定をそのまま反映したもので、願望や設計意図で
はない:

| ツール | Claude Code（デフォルト） | Lens viewer（`PM_LENS=1`） | Desktop outbox host（`PM_LENS=1` + `PM_DESKTOP_WRITE=1`） |
|---|---|---|---|
| `pm_recall` / `pm_status` 等の read | 可 | 可（本体 `.pm/memory.db` は read-only のまま） | 可 |
| `pm_decision_query` | 可 | 可（`decisions.yaml` と `.pm/decision_lineage/` を書かずに読む） | 可 |
| `pm_decision_brief` | 可 | 可（`decisions.yaml`、その ADR の lineage、`.pm/decision_policy.yaml` を書かずに読む。`get` と違い、関係を求めてほかの ADR の lineage を走査しない） | 可 |
| `pm_add_decision` / `pm_update_decision` / `pm_add_explanation` / `pm_add_feedback` / `pm_update_decision_posture` | 可 | 不可 | 不可 |
| `pm_outbox_pending` | 可 | 可 | 可 |
| `pm_outbox_remember` / `pm_outbox_log` | 可 | 不可 | 可 |
| `pm_outbox_merge` / `pm_outbox_reject` | 可 | 不可 | 不可 |
| `pm_add_task` 等の mutator | 可 | 不可 | 不可 |

**なぜ Desktop からは merge できないのか（R5）。** 書き込み権限のある
Desktop outbox host からでも `pm_outbox_merge` / `pm_outbox_reject` は
利用できない — これは制限漏れではなく、意図した仕様である。merge は
プロジェクト本体の `.pm/memory.db` へ実際に書き込む工程であり、その一手を
Claude Code 側だけに残しておくことで、2つのホストが同じエントリを二重に
マージしてしまう事故を構造的に防いでいる。保留中のエントリはどちらの
ホストからでも `pm_outbox_pending` で確認できるので、内容を確かめたうえで
Claude Code 側から merge / reject してほしい。この一手間を解消する将来の
クラウド同期機能は計画済みで、それが実装されるまでの案内としてご理解
いただきたい。

**スコープについて正直に: HOME ディレクトリ単位であり、マシン跨ぎではない。**
`~/.pm/desktop/desktop.db` はユーザーの HOME ディレクトリ配下に置かれる
ため、**同一マシン上の** Claude Desktop と Claude Code のセッションを橋渡し
する — 朝 Desktop で書き留めたメモが、午後の Code セッションで読み返せる、
というのがこの機能の範囲である。**2台の異なるマシン間では同期しない。**
別マシンへの Outbox エントリの引き継ぎは、将来のクラウド同期のスコープで
あり、現時点のこの機能が解決するものではない。

**使用例。**

```
# 未マージの Desktop エントリを recall コンテキストに重ね合わせる
pm_recall(project_path=".", include_outbox=true)
# -> 通常の pm_recall レスポンスに outbox_entries[] +
#    outbox_summary{pending_total, project_pending, unscoped_pending, scope}
#    が追加される

# Claude Code でまだ pm_init していないプロジェクト宛てに Desktop から
# 保存しても、保存自体は失敗しない（エラーではなく案内として扱う）
pm_outbox_remember(content="...", source_project="/path/to/new-project")
# -> status: "saved" に加えて warnings[] エントリが付与される:
#    {"code": "unregistered_project",
#     "remediation": "Claude Code が使える場合はそのパスで pm_init し、
#     その後 pm_outbox_merge を実行 ..."}
```

### メンテナンス

| ツール | 説明 |
|---|---|
| `pm_update_rules` | CLAUDE.md / AGENTS.md の PM Lens ルールセクションを最新版に更新（マルチホスト対応、ADR-008）。デフォルト `target=auto` でインストール済 host を自動検出 |
| `pm_update_claudemd` | レガシー alias of `pm_update_rules(target="claude-code")` — v0.6.0 以降 deprecated、v1.0.0 で削除 |

---

## 並行作業ライン（ブランチ対応の継続性）

1 つのリポジトリで複数の作業ライン（本流・論文・教材 等）を並行運用する場合、
PM Lens はライン毎に独立したセッション継続コンテキストを提供します。
トポロジは 2 通り（ADR-028）。

### 推奨: 1 ライン = 1 git worktree（設定不要）

PM Lens はタスク・記憶・セッション要約の**すべて**を `.pm/` を含むディレクトリ単位で
スコープします。`.pm/memory.db` は git 管理外のため、`git worktree` ごとに独立した
ストアが自動的にできます:

```bash
git worktree add ../myproj-paper  paper   # 論文 line
git worktree add ../myproj-edu    edu     # 教材 line
# 元の checkout は本流のまま
```

`cd ../myproj-paper` して `pm_recall` すれば、論文ラインの前回セッションが返ります —
フラグもスキーマもブランチ検出も不要です。3 ライン = 3 エディタウィンドウ。
stash の往復も、切替時のマージ衝突もありません。

### 代替: 1 ディレクトリ + ブランチ対応 `track`

単一ディレクトリで `git checkout` によりラインを切り替える場合は、ブランチ名を
`track` として渡します:

```
pm_recall(track="paper")     # paper ブランチで記録された最後のセッション
```

- ブランチは `pm_session_summary(action="save")` 実行時に自動記録されます。
  `.git/HEAD` を**テキストとして**読むだけで、PM Lens は git を一切起動しません
  （悪意ある `.git/config` によるコード実行 — CVE-2026-45033 / git config-exec 類 —
  を構造的に遮断）。
- 同梱プラグイン利用時は SessionStart hook が現在のブランチを提示するので、最初の
  recall に `track=` を渡せます（`git checkout` 後は再度渡す）。
- そのラインにまだ要約が無い場合（本機能導入前の既存 DB 等）、`pm_recall(track=...)`
  は全体の最新へ graceful fallback し `track_matched: false` を返します —
  初日から壊れません。

#### 論理 track ラベル (`.pm/tracks.yaml`)

作業ラインは概念であり、ブランチは rename・分岐しうる実装詳細です。論理ラベルを
ブランチ **glob** に map しておくと、継続性はブランチ名ではなく「ライン」に従います:

```yaml
# .pm/tracks.yaml
tracks:
  本流: [main]
  論文: [feat/p3-*, research/wave-scattering-*]
  教材: [edu/*]
```

```
pm_recall(track="論文")   # 論文 glob にマッチする全ブランチ横断の最新セッション
```

- **解決はクエリ時**なので、ライン内のブランチ rename・追加が履歴を切りません
  （rename 耐性）。
- `track` には**論理ラベルまたは raw ブランチ名**を渡せます — ラベルが先に解決され、
  それ以外は raw ブランチとして照合されます。
- **後方互換**: `tracks.yaml` が無ければ全ての `track` は raw ブランチ（v1 挙動）。
- マッチ時はレスポンスに `track_branch`（どのブランチ由来か）が含まれます。壊れた
  `tracks.yaml` は raw ブランチ照合に degrade し `warnings[]` で通知されます。

**「最新」の意味（ADR-042/043）**: `pm_recall` / `pm_session_summary` が返す「最新」は
「最後に**作業した**セッション」です — 保存順（id 順）ではなく、実効タイムスタンプ
（`updated_at`、無ければ `created_at`）のミリ秒精度順で、全 recency 読み出しが統一
されています。既存要約の再保存（UPSERT）や同一秒内の連続保存でも、最後に触った要約が
正しく選ばれます。時計が進んだ状態（NTP ずれ・VM スナップショット復元）で保存された
未来タイムスタンプは次回オープン時に自動修復されるため、「次に保存したものが最新になる」
性質は常に保たれます。読み出しは式インデックスで供給され、要約が積み上がっても
フルスキャンに劣化しません。要約の剪定は
`pm_memory_cleanup(summaries_keep_latest=N)` — 各ブランチグループの最新 1 行は常に
保護されるため、`track=` recall と `tracks.yaml` 解決は剪定後も壊れません。直近の
ambiguity window 内の要約が削除対象に入る場合は、並行実行中セッションの検知を
壊しうるため**剪定自体を拒否**します（`summaries.blocked=true`・削除ゼロ・warnings[]
通知。dry-run では `summaries.would_block` で予告）。承知の上で実行するなら
`summaries_force=true` を渡します。`keep_latest`（memories 側）にも同じ `N >= 1` の
下限が適用されます。

---

## データ構造

タスクデータはプレーン YAML、記憶は SQLite で保存:

```
your-project/
└── .pm/
    ├── .gitignore          # pm_init が一度だけ書く。下のデータベースを git から外す
    ├── project.yaml        # プロジェクトメタ情報
    ├── tasks.yaml          # タスク（ステータス・優先度・依存関係）
    ├── decisions.yaml      # ADR (Architecture Decision Records)
    ├── decision_lineage/   # ADR ごとの lifecycle・申告・links・events・事実・説明・返事
    ├── decision_policy.yaml # プロジェクトの姿勢と変更の履歴（設定した時に作る）
    ├── knowledge.yaml      # 構造化ナレッジレコード
    ├── workflows.yaml      # ワークフローインスタンスと状態
    ├── milestones.yaml     # マイルストーン定義
    ├── risks.yaml          # リスク・ブロッカー
    ├── memory.db           # セッション記憶（SQLite + FTS5）
    ├── workflow_templates/ # カスタムワークフローテンプレート（任意）
    ├── tracks.yaml         # 論理 track ラベル → ブランチ glob（任意、ADR-028）
    └── daily/
        └── 2026-04-08.yaml # 日次ログ（自動生成）

~/.pm/
├── registry.yaml           # グローバルプロジェクトインデックス
└── memory.db               # 横断検索用メモリインデックス
```

YAML ファイルは人間が読め、手動編集しても壊れません。メモリ DB はセッションデータの正本で、`~/.pm/memory.db` が横断検索を可能にします。

**何をコミットするか。** YAML ファイルと `decision_lineage/` は git で追跡する前提です。SQLite のファイルは違います。`pm_init` は次の行を持つ `.pm/.gitignore` を書きます（既にある `.gitignore` は書き換えません）。

```
drafts.db*
x_drafts.db*
memory.db*
*.db-wal
*.db-shm
.locks/
```

- `drafts.db`（古いプロジェクトでは `x_drafts.db`）は **redact 前**の下書き本文を持ちます。無視したままにしてください。
- `memory.db` は既定で無視します（バイナリで、私的なメモを含みうるため）。追跡したい場合は `memory.db*` の行を削除します。`-wal` / `-shm` は無視されたままなので、追跡したコピーに最新の行が入っていないことがあります。
- 0.18.1 より前に作ったプロジェクトには `.pm/.gitignore` がありません。`.pm` にデータベースがあると `pm_status` が `pm_gitignore_missing` の通知を返します。`pm_init` をもう一度実行するか、上の行でファイルを作ってください。git の管理外のプロジェクトと、プロジェクト直下の `.gitignore` が `.pm/` を丸ごと無視しているプロジェクトには、この通知は出ません。それ以外の方法（グローバルの除外設定や、親ディレクトリの `.gitignore`）で `.pm/` を無視している場合は、この通知を無視して構いません。git が既に追跡しているファイルは追跡されたままです（無視ルールは追跡を外しません。`git rm --cached` を使います）。

---

## CLAUDE.md / AGENTS.md 統合

`pm_init` が `CLAUDE.md` に PM Lens 節を追加し、`pmlens update-rules` がそれ
（と Codex・Cursor・Grok Build 向けの `AGENTS.md`）を最新に保ちます。節は手で
写さず、ツールに書かせてください。節には版があり、見出しに版番号が出て、
プロジェクトの節が古くなると pmlens が警告します。

節がモデルに求めること（template v15、ADR-054）:

- プロジェクトの作業に取りかかる時に `pm_status`・`pm_recall`・`pm_next` で一度
  状況を把握する（無関係な単発の質問では行わない）。
- 作業に合わせてタスク・日次ログ・記憶を更新し（コードではなくプロジェクト管理の記録）、
  ツールの `warnings[]` はすべてユーザーに伝える。
- ADR の記録は確認してから行い、ワークフローの承認ゲートではユーザーを待つ。
- コミットはユーザーの依頼（またはユーザーが始めたワークフローの手順）がある時
  だけ行い、自分が加えた差分だけを含める（既存の変更が混ざる時は先に確認する）。
- redact していない下書きを見せない、`raw_content` を表に出さない、下書きを
  投稿・送信しない。

---

## Tips: PM Lens を最大限に活用するために

### 推奨ワークフロー

```
1. インストール＆登録      →  pipx install pmlens && pmlens install
2. Claude Code を起動      →  (インストール後に再起動)
3. プロジェクト初期化      →  「PM初期化して」
4. タスク追加              →  「タスク追加：ユーザー認証を実装」
5. タスクに着手            →  「MYAPP-001 に着手」
6. タスク完了              →  「MYAPP-001 完了」
7. レビューで課題発見      →  「MYAPP-001 に課題がある：…」（子イシュー作成）
8. セッション終了          →  「セッションまとめて」（要約＋ログを自動保存）
```

### Compaction（コンテキスト圧縮）対策

Claude Code はセッションが長くなると、会話のコンテキストを自動的に圧縮（compact）します。これにより、前半のやり取りの詳細が失われる場合があります。PM Lens のメモリ機能でこれを防げます：

| 状況 | やるべきこと |
|---|---|
| 重要な発見をした | `pm_remember` で即座に記録 — セッション終了を待たない |
| 設計の議論が終わった | 結論を `pm_remember` でまとめて保存 |
| `/clear` する前 | 先に `pm_session_summary` を実行 |
| Compaction 後にコンテキストが薄い | `pm_recall` で前の文脈を復元 |
| 新しいセッションを開始 | `pm_recall` + `pm_status`（CLAUDE.md ルール設定済みなら自動） |

**基本原則:** 早めに、こまめに保存する。Compaction のタイミングは予測できません — 残す価値のある情報は、その場で記録しましょう。

### セッション継続性

PM Lens のメモリ層が、セッション間の情報断絶を防ぎます：

```
セッション 1                          セッション 2
  │                                     │
  ├─ pm_remember（発見を記録）           ├─ pm_recall ← コンテキスト復元
  ├─ pm_remember（判断を記録）           ├─ pm_status ← 現在の状態
  ├─ pm_session_summary                 │
  └─ （セッション終了）                  └─ （シームレスに継続）
```

### 自動 Hook（ライフサイクル強制）

PM Lens は初回セッション開始時（`pm_status`）に Claude Code の hook を自動インストールします。進行中のタスクがある PM Lens プロジェクトで `git ... commit` を実行すると、PostToolUse hook が `hookSpecificOutput.additionalContext` としてリマインドを会話に加えます。そのコミットでタスクが完了したなら `pm_update_task` で done にして `pm_log` に記録し、中間コミットなら何も変えないよう促します。

- Hook は `~/.claude/settings.json` にグローバルにインストール
- 既存のユーザー hook は保全（PM Lens の hook は追記、上書きしない）
- `settings.json` が存在するのに読めない、または JSON オブジェクトとして解釈できない場合は一切書き込まない。`pm_status` が `hooks_settings_unreadable` の警告を返し、`pmlens install-hooks` / `pmlens uninstall-hooks` は非ゼロで終了する（ファイルを手で直すまで）。書き込む時は一時ファイルからの置き換えで行い、ファイルのモードは保つ（ファイルを直接書き換えることはしない）
- 読み取り専用の `settings.json`、書き込めないディレクトリにある `settings.json`、存在しないディレクトリを指すリンクになっている `settings.json`、UTF-8 として書き戻せない文字列（`"\ud83d"` のようなサロゲートペアの片方だけ）を含む `settings.json` には書き込まない。`pm_status` は `hooks_settings_not_writable` の警告を返し、上の2つのコマンドは非ゼロで終了する
- 手動操作不要 — アップグレード時も自動インストール
- 手動管理: `pmlens install-hooks` / `pmlens uninstall-hooks`

### マルチプロジェクト管理

```
> 「~/projects 以下のプロジェクトを探して」    # 自動スキャン＆登録
> 「全プロジェクトの状態」                      # ポートフォリオ一覧
> 「'auth' で横断検索して」                     # 全プロジェクト横断検索
> 「全プロジェクトのダッシュボード」             # ポートフォリオ HTML
```

---

## CLI コマンド

```bash
pmlens install             # MCP サーバー登録 (default: Claude Code のみ — 後方互換)。
                           # マルチホスト対応で --target {auto,all,claude-code,codex} を指定可能。
                           # --dry-run で書き込みなしの preview。詳細は「マルチホスト対応」セクション参照。
pmlens uninstall           # install と対称（同じ --target / --dry-run セマンティクス）
pmlens serve               # MCP Server 起動（Claude Code が自動で呼び出す）
pmlens discover .          # .pm/ を持つプロジェクトをスキャン
pmlens status              # ターミナルからステータス確認
pmlens context-inject      # セッションコンテキストを stdout に出力（hook 連携用）
pmlens prompt-pack         # バックログを貼り付け可能なプロンプト集として書き出し（ADR-041）
                           # --tag/--phase/--priority/--task-id/--format {markdown,html}
                           # --group-by {none,phase,track} / --out / --project
pmlens migrate             # pm-agent からの移行（MCP 登録の切り替え）
pmlens update-rules        # PM Lens ルールを CLAUDE.md / AGENTS.md に注入（ADR-008）。
                           # --target {auto,all,claude-code,codex} (default: auto)
                           # --dry-run / --all (登録された全プロジェクトに適用)
pmlens update-claudemd     # レガシー: このプロジェクトの CLAUDE.md のみ（--all は廃止。update-rules --all を使う）。v0.6.0 以降 deprecated
pmlens install-hooks       # Claude Code の hook を手動インストール（通常は pm_status で自動）
pmlens uninstall-hooks     # PM Lens の hook を削除
```

---

## アーキテクチャ

図解版の概要（モジュールマップ、Lens RO_ALLOWLIST 付き MCP ツールカタログ、
Lens モードフロー、ワークフロー状態機械、タスク / イシューライフサイクル、
データレイアウト、配布チャネル）は
**[`docs/architecture.html`](docs/architecture.html)** を参照してください。
外部依存のない単一の静的ファイルなので、ブラウザで直接開けます。

```
Claude Code Session
  │
  ├── CLAUDE.md 自動行動ルール
  ├── PostToolUse hooks（自動インストール）
  ├── Skills（super-research 等）
  │
  └── MCP Server (stdio)
        └── pmlens serve
              │
              ├── server.py    → 50 MCP ツール + 互換名2個 (FastMCP)
              ├── models.py    → Pydantic v2 データモデル (18 models, 26 enums)
              ├── storage.py   → YAML 読み書き
              ├── workflow.py  → ワークフローエンジン (state machine)
              ├── memory.py    → SQLite メモリストア + FTS5 検索
              ├── recall.py    → セッションコンテキスト構築（トークン予算制御）
              ├── hooks.py     → Claude Code hook ハンドラ + インストーラー
              ├── context.py   → CLI コンテキスト注入
              ├── velocity.py  → ベロシティ計算・リスク検知
              ├── dashboard.py → HTML/テキスト ダッシュボード (Jinja2) + ワークフロー進捗 + ナレッジマップ
              ├── discovery.py → プロジェクト情報自動推定
              └── installer.py → マルチホスト MCP 登録 (ADR-007)
                                   ├─ install_claude_code() → claude mcp add (subprocess)
                                   ├─ install_codex()       → ~/.codex/config.toml (tomlkit)
                                   └─ install(target=...)   → orchestrator + InstallSummary

データレイヤー (pmlens serve 経由でアクセス):
  ├── project-A/.pm/ (YAML + workflows + knowledge + memory.db)
  ├── project-B/.pm/ (YAML + workflows + knowledge + memory.db)
  └── ~/.pm/registry.yaml + memory.db
```

---

## pm-server からの移行

以前の名称 **PM Server**（`pm-server`）でインストールしていた場合:

何も壊れません — `pip install pm-server` / `uvx pm-server` はそのまま動作します（`pm-server` ディストリビューションは `pmlens` に依存する薄いラッパーになりました）。新しい名称に移行するには:

```bash
pip install -U pmlens          # または: pipx install pmlens
pmlens migrate-from-pm-server  # MCP サーバーを再登録 + 設定を移行
# Claude Code を再起動
```

`migrate-from-pm-server` の実行内容:
- MCP サーバー `pm-server` → `pmlens` を再登録（Claude Code + Codex）
- `mcp__pm-server__*` → `mcp__pmlens__*` の権限を書き換え（追加方式・既存を壊さない）
- 編集する全ファイルにタイムスタンプ付きバックアップを作成

`.pm/` のデータは**そのまま**です。詳細は `docs/MIGRATION.md` を参照してください。

## pm-agent からの移行

以前の `pm-agent` パッケージから移行する場合:

```bash
pip uninstall pm-agent
pip install -U pmlens
pmlens migrate       # MCP 登録を pm-agent → pmlens に切り替え
# Claude Code を再起動
```

`migrate` コマンドの実行内容:
- 旧 `pm-agent` の MCP 登録を解除
- 新 `pmlens` を MCP サーバーとして登録
- `~/.pm/registry.yaml` の整合性チェック
- `CLAUDE.md` 内の `pm-agent` への言及があれば警告

`.pm/` ディレクトリのデータは**そのまま使えます** — データ移行は不要です。

---

## 動作要件

- Python 3.11+
- Claude Code（MCP サポート付き）

### 依存パッケージ

- [FastMCP](https://github.com/jlowin/fastmcp) — MCP サーバーフレームワーク
- [Pydantic](https://docs.pydantic.dev/) v2 — データバリデーション
- [PyYAML](https://pyyaml.org/) — データ永続化
- [Click](https://click.palletsprojects.com/) — CLI フレームワーク
- [Jinja2](https://jinja.palletsprojects.com/) — ダッシュボードテンプレート

---

## 開発

```bash
git clone https://github.com/flc-design/pmlens.git
cd pmlens
pip install -e ".[dev]"
pytest                  # 1,000+ テスト
pytest --cov            # カバレッジ計測（分岐網羅、未到達行を表示）
ruff check src/         # リント
ruff format src/        # フォーマット
```

---

## 設計原則

1. **Zero Configuration** — `pip install` + 1コマンドで完了
2. **Auto-everything** — 検出・登録・推定はすべて自動
3. **Git-friendly** — プレーンテキスト YAML、`git diff` で追跡可能
4. **Human-readable** — 手動編集しても壊れない
5. **AI-native** — Claude Code が自然に読み書きできるフォーマット
6. **Non-invasive** — `.pm/`、`CLAUDE.md` / `AGENTS.md` の印を付けた節、変更前のファイルの控え（`.bak`）を加える。コードは変更しない

---

## サポートと貢献

pmlens は FLC design Co., Ltd. が、できる範囲で保守しています。

- **サポートする版**: PyPI の最新リリースだけです。セキュリティ修正を含むすべての修正は新しいリリースに入れ、古い版には戻しません。
- **動作環境**: CI は Linux と Python 3.11〜3.14 で実行し、macOS では私たち自身が仕事で使っています。Windows では試験していません。
- **不具合の報告**: [GitHub Issues](https://github.com/flc-design/pmlens/issues) へ。日本語でも英語でも構いません。返信までの期間は約束していません。
- **脆弱性の報告**: Issue には書かず、非公開で報告してください。手順は [SECURITY.md](https://github.com/flc-design/pmlens/blob/main/SECURITY.md) にあります。
- **プルリクエスト**: 不具合の修正を歓迎します。新機能や大きな変更は、コードを書く前に Issue で相談してください。詳しくは [CONTRIBUTING.md](https://github.com/flc-design/pmlens/blob/main/CONTRIBUTING.md) にあります。
- **無償のまま残すもの**: いま 1 人で使える機能は、すべて無償のオープンソースのまま提供します。機能を変えたり廃止したりすることはありますが、有償の製品へ移すことはありません。対象は既存の機能だけです。今後追加する機能と、保守を続ける期間は約束に含みません。

---

## 商標に関する注記

「PM Lens」™ は FLC design Co., Ltd. の商標であり、本プロジェクトの表示名として
使用しています。本体は PyPI 上で `pmlens` として配布され、Python のインポート名
（`pmlens`）・MCP サーバー名も `pmlens` を採用しています。後方互換のため、
`pm-server` という名前のラッパーディストリビューションも PyPI 上で引き続き提供されます。

本プロジェクトは以下の製品・サービスと一切の **提携・後援・スポンサー関係はありません**:

- **Microsoft Project Server** / Project Online / Project for the web（Microsoft Corporation）
- **Percona Monitoring and Management**（PMM Server）（Percona LLC）
- **Apple Carbon Print Manager**（廃止された ApplicationServices フレームワーク内の `PMServer` opaque type）（Apple Inc.）
- **Informatica PowerCenter**（`pmserver.exe` Integration Service デーモン）（Informatica LLC）
- **Lens**（Kubernetes IDE）（Mirantis, Inc.）
- その他、類似の用語を使用する製品・ベンダー・サービス全般

すべての商標は各所有者に帰属します。

---

## ライセンス

MIT — Shinichi Nakazato / FLC design Co., Ltd.
