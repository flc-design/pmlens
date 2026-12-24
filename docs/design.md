# PM Lens — Claude Code プロジェクト管理システム設計書

**Version**: 0.5.0
**Date**: 2026-04-16
**Author**: Shinichi Nakazato / FLC design Co., Ltd.
**Status**: Implemented (Phase 1-7 complete)
**License**: MIT
**PyPI**: `pmlens`
**GitHub**: `github.com/flc-design/pmlens`

---

## 変更履歴

| Version | Date | 変更内容 |
|---|---|---|
| 0.1.0 | 2026-04-03 | 初版設計 |
| 0.2.0 | 2026-04-03 | MCP ツール詳細化、パッケージ構成追加 |
| 0.3.0 | 2026-04-08 | パッケージ名 `pm-agent` → `pm-server` に変更。installer.py を `claude mcp add` 方式に修正。pm_discover デフォルトパス修正。migrate コマンド追加。実装完了状況を反映 |
| 0.4.0 | 2026-04-15 | Memory Layer (Phase 1-4) 完了。SQLite + FTS5 セッションメモリ、横断検索、運用ツール実装。子イシュー機能追加。PyPI v0.3.3 公開 |
| 0.5.0 | 2026-04-16 | Workflow Engine (Phase 5)、Knowledge Records (Phase 6)、Super Research & Skill エコシステム (Phase 7) 実装。ダッシュボードにワークフロー進捗・知識マップ追加。30 MCP ツール、406テスト |
| 0.9.x | 2026-06-06 | branch-aware セッション継続性 (§3.4 / ADR-028)。`pm_recall(track=)` + `SessionSummary.branch`、`.git/HEAD` テキスト解析によるブランチ検出（git に shell out しない）、worktree 主トポロジ。SynapticLedger ADR-034 対応 |

---

## 1. 概要

### 問題

Claude Code でコードは高速に書けるが、以下が欠如している：

- **進捗の可視化** — 今どこまで進んでいるか分からない
- **タスクの優先順位** — 次に何をやるべきか判断できない
- **プロジェクト横断の俯瞰** — 複数プロジェクトの状態を一覧できない
- **意思決定の記録** — なぜその設計にしたかが消える
- **ブロッカーの検知** — 依存関係で止まっているタスクに気づかない

### 解決策

Claude Code の MCP Server として動作する PM Lens。
**ワンコマンドインストール、ゼロ設定で動く。**

```
$ pipx install pmlens
$ pmlens install     ← Claude Code MCP 設定を自動注入

# Claude Code で
> PM初期化して
✓ .pm/ 作成
✓ レジストリ自動登録
✓ git/README からプロジェクト情報推定
```

---

## 2. ユーザー体験

### 2.1 インストール（1回だけ）

```bash
pipx install pmlens
pmlens install
```

`pmlens install` が実行すること：

1. `~/.pm/` ディレクトリ作成
2. `~/.pm/registry.yaml` 初期化（空のプロジェクトリスト）
3. Claude Code MCP 設定の自動注入（`claude mcp add` コマンド経由）：

```python
subprocess.run([
    "claude", "mcp", "add",
    "--scope", "user",
    "pmlens",
    "--",
    shutil.which("pmlens"), "serve"
], check=True)
```

4. 完了メッセージ：
```
✓ PM Lens installed successfully!
  - MCP server registered in Claude Code (user scope)
  - Restart Claude Code to activate
```

### 2.2 プロジェクト初期化（プロジェクトごと）

Claude Code で対象プロジェクトに `cd` して、自然言語で指示するだけ：

```
> PM初期化して
> このプロジェクトのPM始めて
> pm init
```

PM Lens が自動でやること：

1. カレントディレクトリに `.pm/` を作成
2. `~/.pm/registry.yaml` にパスを自動登録
3. プロジェクト情報の自動推定：
   - `package.json` / `pyproject.toml` / `Cargo.toml` → プロジェクト名・バージョン
   - `.git` → リポジトリURL
   - `README.md` → プロジェクト概要
4. 推定結果を表示して確認を求める

```yaml
# 自動生成される project.yaml の例
name: my-app
display_name: "My App"
version: 1.2.0
status: development
started: 2026-04-08
repository: https://github.com/user/my-app
description: "Web application with REST API"
```

### 2.3 日常の使い方

```
> 進捗は？              → pm_status（自動でカレントプロジェクトを検出）
> 次にやること           → pm_next
> ダッシュボード見せて    → pm_dashboard（HTMLを生成・表示）
> 全プロジェクトの状態    → pm_dashboard()（横断ビュー）
> タスク追加：○○を実装   → pm_add_task
> MYAPP-003 完了         → pm_update_task
> この設計にした理由を記録 → pm_add_decision
> ブロッカーある？        → pm_blockers
```

### 2.4 自動行動（CLAUDE.md による）

各プロジェクトの CLAUDE.md に自動行動ルールを記述：

- **セッション開始時** — pm_status + pm_next を自動実行
- **タスク着手時** — ステータスを in_progress に変更
- **タスク完了時** — ステータス更新 + pm_log + 次の推薦
- **設計決定時** — ADR 記録を提案
- **ブロッカー発見時** — タスクを blocked に変更 + リスク登録

---

## 3. アーキテクチャ

### 3.1 全体構成

```
┌──────────────────────────────────────────────┐
│  Claude Code Session                         │
│                                              │
│  ┌──────────────┐    ┌────────────────────┐  │
│  │  CLAUDE.md   │    │  PM MCP Server     │  │
│  │  自動行動    │───▶│ (pmlens serve)     │  │
│  │  ルール      │    │                    │  │
│  │              │    │  FastMCP (stdio)   │  │
│  └──────────────┘    └─────────┬──────────┘  │
│                                │              │
└────────────────────────────────┼──────────────┘
                                 │
                    ┌────────────┴────────────┐
                    ▼                         ▼
        project-A/.pm/              project-B/.pm/
        ├── project.yaml            ├── project.yaml
        ├── tasks.yaml              ├── tasks.yaml
        ├── decisions.yaml          ├── decisions.yaml
        └── daily/                  └── daily/
                    ▲
                    │
            ~/.pm/registry.yaml
            (全プロジェクトのインデックス)
```

### 3.2 プロジェクトパスの自動検出

MCP ツールの `project_path` を省略可能にする。省略時のフォールバック：

```python
def resolve_project_path(project_path: str | None = None) -> Path:
    if project_path:
        return Path(project_path)
    
    # 1. 環境変数 PM_PROJECT_PATH
    if env_path := os.environ.get("PM_PROJECT_PATH"):
        return Path(env_path)
    
    # 2. カレントディレクトリから上方向に .pm/ を探索
    cwd = Path.cwd()
    for parent in [cwd, *cwd.parents]:
        if (parent / ".pm").is_dir():
            return parent
    
    # 3. 見つからなければエラー
    raise ProjectNotFoundError("No .pm/ directory found. Run pm_init first.")
```

### 3.3 データモデル

```
.pm/
├── project.yaml        # プロジェクトメタ情報
├── tasks.yaml          # タスク一覧・状態
├── decisions.yaml      # ADR (Architecture Decision Records)。status は lifecycle の射影
├── decision_lineage/   # ADR ごとの lifecycle・申告・links・events（ADR-056 S1）と
│   │                   #   fact_core・explanations・feedback（S2）
│   └── ADR-001.yaml
├── decision_policy.yaml # プロジェクトの姿勢と変更の履歴（ADR-058 S2。設定した時に作る）
├── milestones.yaml     # マイルストーン定義
├── risks.yaml          # リスク・ブロッカー
├── .locks/             # filelock のロックファイル（自己 ignore の .gitignore 付き。§6.7）
└── daily/
    └── 2026-04-08.yaml # 日次ログ（自動生成）
```

`.pm` の中身はリポジトリが同梱できるので、信用しない入力として扱う。台帳は、読む時も書く時も
`.pm` より下でリンクをたどらず（`storage._load_yaml(root=pm_path)`・`_save_yaml(root=pm_path)`）、
通常のファイル以外・64 MiB を超えるファイル・UTF-8 でないファイルは、中身を引用しないエラーにする。
`.pm` 自体のリンクはユーザーの選択なので従う。`~/.pm` の registry と同梱のテンプレートは対象外。

`memory.db` と下書きの DB（`drafts.db` / `x_drafts.db`）は `safe_sqlite.connect_store` だけで開く。
リンクを拒むほか、何かを書く前に `sqlite_master` の文を pmlens 自身の DDL（`StoreSchema`）と照合し、
一致しないトリガー・仮想テーブル、すべてのビュー、pmlens の表の生成列、定義の違う `x_drafts` が
あれば拒む。ユーザーが
足した普通の表と索引は許す。トリガーか FTS の定義を変える時は、以前の版が作った DB を拒まないよう、
古い文も許可リストに残す（tests/test_store_schema.py が v0.3.3〜v0.18.1 の文を固定している）。

下書きのうち投稿に使う欄は hook・body・hashtags で、`pm_redact_draft` がすべて redact する。hashtags には
`redacted_*` の列が無い（`x_drafts` の定義は変えられない）ので、redact した値で上書きし、report に
`hashtags_scrubbed: true` を残す。確認待ちの一覧は、この印のある行だけ hashtags を返す。無い行（redact の前、
redact せずに却下、v0.18.1 以前の redact）では null にし、`hashtags_withheld: true` を付ける。

#### project.yaml

```yaml
name: my-app
display_name: "My App — Web Application"
version: 1.2.0
status: development  # design | development | testing | maintenance | archived
started: 2026-04-08
owner: user
repository: https://github.com/user/my-app
description: "REST API を持つ Web アプリケーション"

phases:
  - id: phase-1
    name: "Backend API"
    status: active    # planned | active | completed
    target_date: 2026-05-15
  - id: phase-2
    name: "Frontend"
    status: planned
    target_date: 2026-06-15

health:
  velocity: null
  blockers: 0
  overdue: 0
```

#### tasks.yaml

```yaml
tasks:
  - id: MYAPP-001
    title: "ユーザー認証 API 実装"
    phase: phase-1
    status: todo      # todo | in_progress | review | done | blocked
    priority: P0      # P0 | P1 | P2 | P3
    assignee: claude-code
    estimate_hours: 8
    actual_hours: null
    depends_on: []
    blocked_by: []
    tags: [api, auth]
    created: 2026-04-08
    updated: 2026-04-08
    description: |
      JWT ベースのユーザー認証エンドポイント実装。
    acceptance_criteria:
      - POST /auth/login でトークン発行
      - トークンの有効期限と更新フロー
```

#### decisions.yaml

```yaml
decisions:
  - id: ADR-001
    title: "認証方式に JWT を採用"
    date: 2026-04-08
    status: accepted  # proposed | accepted | deprecated | superseded（lifecycle の射影。下記）
    context: |
      セッションベース認証と JWT 認証を比較検討。
      マイクロサービス化を見据えてステートレスな方式が望ましい。
    decision: |
      JWT (RS256) を採用。リフレッシュトークンで長期セッションに対応。
    consequences:
      positive:
        - サーバー側でセッション状態を保持しない
        - マイクロサービス間の認証が容易
      negative:
        - トークン失効の即時反映が困難
      mitigations:
        - 短い有効期限（15分）+ リフレッシュトークンで緩和
```

status の値は上の 4 値に固定する（旧版の pmlens と Desktop 拡張は 4 値以外を含む
decisions.yaml 全体を読めなくなるため。tests/test_ledger_forward_compat.py が固定）。
4 値で表せない状態は、次の lineage に持たせる。

#### decision_lineage/ADR-NNN.yaml（Decision Lineage S1 / ADR-056・057・058）

ADR 1 件につき 1 ファイル。ADR の本文は decisions.yaml だけにあり、lineage は本文を
写さない。lineage の `lifecycle` が正で、decisions.yaml の `status` はその射影である。
読み書きの実装は `lineage.py`（読み取りと純関数。書き込みもロックもしない）と
`storage.py` の 2 つの複合関数（`add_decision_with_lineage` /
`change_decision_lineage`）に分かれる。

```yaml
# PM Lens - decision_lineage/ADR-059.yaml
schema: 1
decision_id: ADR-059
anchor:                       # どの ADR の lineage かを確かめる指紋（本文は写さない）
  date: '2026-10-05'          # 作成時の ADR の date
  title_sha256: 3f1c…         # 作成時の ADR の title の SHA-256（UTF-8）
recorded_at: '2026-10-05T03:12:00Z'   # サーバーが刻む UTC。後から作った lineage では null
declared:                     # 呼び出し元の申告。サーバーは検証しない
  origin: ai_auto             # ai_auto | ai_proposed_human_decided | human | unknown
  recorded_timing: before_impl  # before_impl | during_impl | post_hoc | unknown
  decision_kind: technical    # spec_policy | premise_dependent | technical | unknown
lifecycle: proposed           # proposed | adopted | deprecated | superseded | rejected | reverted
links:                        # この ADR から出る関係（superseded_by だけは逆向きの例外）
  supersedes: []
  superseded_by: []
  amends: []
events:                       # 追記だけ。1 回の呼び出しの event は同じ at を持つ
- at: '2026-10-05T03:12:00Z'
  kind: created               # created | lineage_started | lifecycle | link | declared |
  lifecycle: proposed         #   evaluation | note | status_reprojected
  status: proposed
  via: pm_add_decision
# S2 の区分（fact_core / explanations / feedback）は下の「S2 の区分」。S1 の版は値ごと保持する
```

**射影（lifecycle → decisions.yaml の status）**

| lifecycle | status | 補足 |
|---|---|---|
| proposed | proposed | |
| adopted | accepted | |
| deprecated | deprecated | |
| superseded | superseded | superseded に入る時は superseded_by が必須 |
| rejected | deprecated | 旧版の画面で有効な指針に見せない |
| reverted | superseded_by があれば superseded、無ければ deprecated | |

`lineage.project_status` は全関数で、どの入力にも 4 値のどれかを返す。lineage の無い
ADR は status から逆に導く（proposed → proposed、accepted → adopted、deprecated →
deprecated、superseded → superseded、未知の値 → なし）。この時は `derived` として
示し、`recorded_at` と申告は「記録なし」（`not_recorded`）として扱う。読み取りで
ファイルを書き換えて移行することはしない。

**読み取り**（`lineage.read_lineage_raw` と純関数 `lineage_view`。ロックを取らず、何も作らない）

- `os.open(O_RDONLY | O_NOFOLLOW | O_NONBLOCK)` で開いた fd に `fstat` を掛け、通常の
  ファイルで 256 KiB（`MAX_LINEAGE_BYTES`）以下の時だけ読む。シンボリックリンク・FIFO・
  ディレクトリ・巨大なファイル・壊れた YAML は、例外にせず `decision_lineage_unreadable`
  の注記を付けて derived で返す。
- lineage を ADR に帰属させるのは、id が `re.fullmatch(r"ADR-[0-9]{1,6}")` に合い、
  decisions.yaml で重複せず、`decision_id` が一致し、anchor が（あれば）一致する時だけ。
  anchor の不一致は、旧版が孤立した lineage の番号を新しい ADR に使い回した場合などで、
  lineage の値を出さない。手で title や date を直した時は、lineage から `anchor` を
  消すと次の書き込みが付け直す。
  decisions.yaml に `date` キーの無い ADR では、モデルの既定値（今日）が日ごとに変わり、
  書き直しで別の日付に固定されるので、`anchor.date` を null にして title だけを照合する。
- 表示は許可リストのフィールドの str だけで組み立てる。未知のキーは名前だけを返し、
  注記とメッセージに例外の本文（`str(exc)`）を入れない（`lineage.error_summary` の、
  内容を引用しない要約だけ。YAML の行・列、または不正なレコードの位置・ID の形をした id・
  フィールド名・pydantic のエラー型。PMSERV-266）。

**書き込み**（`storage.py`。読み込んだ dict を直接変え、未知のキーをどの深さでも保つ）

- 起票: decisions → `decision_lineage-ADR-NNN` の順にロックを取り、decisions.yaml →
  lineage の順に書く。既にあるファイル（シンボリックリンクを含む）は上書きしない。
  `decision_lineage/` がシンボリックリンクなら、decisions.yaml も書かずに拒否する。
  採番は decisions.yaml の id と lineage のファイル名（`ADR-*.yaml` のうち id の正規表現に
  合うもの）の最大値 + 1 で、999,999 を超えるなら書く前に `decision_id_exhausted`。
  起票の経路は pm_add_decision で、status は proposed（既定、ADR-059）か accepted だけを
  受け取り、lifecycle はそれぞれ proposed / adopted で始まる。models.py の
  `Decision.status` の既定値（accepted）は status キーを持たない既存レコードの読み方で、
  ツールの既定値とは別物なので変えない。
- 更新: 同じ順にロックを取り、lineage → decisions.yaml の status の順に書く。遷移表
  （`lineage.allowed_to`）と不変条件を、ロックの中で現在の状態に対して検査する。
  呼び出しの前から status と lineage が食い違っている時は、lifecycle を明示した呼び出しだけが
  status を書き直す。書き込みを拒否する形（mapping でない、id 違い、未知の schema・
  lifecycle、型の違う links / events / declared、anchor の不一致）と、変更後に 256 KiB を
  超える場合は、何も書かずにエラーを返す。更新の経路は pm_update_decision（§4）。
  lineage を書いた後で decisions.yaml を書けなかった時は `decision_status_not_projected` を
  返し（`decision_status_mismatch_resolved` は返さない）、同じ lifecycle を指定した再実行が
  射影し直す。既知の限界: 書く順序が lineage → decisions.yaml なので、lineage の event
  （lifecycle の `status` 欄と `status_reprojected`）は射影しようとした値の記録で、
  decisions.yaml に反映されたことは示さない。射影の失敗を繰り返すと、再実行のたびに
  `status_reprojected` が積まれる。

#### decision_lineage/ADR-NNN.yaml の S2 の区分（Decision Lineage S2 / ADR-056・058）

S2 は「1 件の判断について、説明 → 対話 → 修正 → 記録を最後まで通す」段階で、lineage に
トップレベルの区分を 3 つ足す（詳細は `docs/issues/DESIGN_decision-lineage-s2.md`）。足すだけの
変更なので schema は 1 のまま。S1 の版（0.17.0）の書き手はこれらを値ごと保持し、読み手は
区分の名前だけを `unknown_keys` に出す。`fact_core` の無い lineage は版 0 として扱う。

```yaml
fact_core:
  version: 2
  recorded_reversibility: code_revertable  # ツールが版を書いた時の F-revert の値（ツールだけが書く）
  items:                                   # 現行の版の全項目（30 件・各 500 字・合計 6,000 字まで）
  - {id: F-what, text: …, source: proposal, since: 1}   # source は常に proposal（サーバーが書く）
  - {id: F-change, text: …, source: proposal, since: 1}
  - {id: F-revert, text: …, reversibility: code_revertable, source: proposal, since: 1}
  - {id: F-weak, text: …, source: proposal, since: 1}
  - {id: F-uncertain, text: …, confidence: medium, source: proposal, since: 1}
  - {id: F-premise.1, text: 利用者は当面 30 人以下, source: proposal, since: 2}
  retired_ids: []                          # 一度使って今は無い番号付き ID（使い回さない）
  previous_values:                         # 改版で値が変わった・消えた項目の、変わる前の値
  - {id: F-premise.1, last_version: 1, text: 利用者は当面 10 人以下, source: proposal}
explanations:
  last_number: 1                           # 採番の下限（手で項目を移しても番号を使い回さない）
  items:
  - id: ADR-059.EX-1
    at: '2026-10-23T01:05:00Z'
    via: pm_add_explanation
    fact_core_version: 1
    fact_ids_present: true                 # D4（事実の網羅）を通ったものだけを保存する
    paragraphs:
    - {fact_ids: [F-what], text: …}
    question: {question_kind: premise_check, fact_ids: [F-premise.1], text: …}
feedback:
  last_number: 1
  items:
  - id: ADR-059.FB-1
    at: '2026-10-23T01:10:00Z'
    via: pm_add_feedback
    feedback_kind: premise_mismatch        # 8 種（FeedbackKind）
    text: 来年は 30 人くらいになる          # ユーザーの言葉（redact してから保存）
    fact_core_version: 1
    explanation_id: ADR-059.EX-1
    fact_ids: [F-premise.1]
    respondent_scope: can_judge            # 申告。サーバーは検証しない
events:                                    # S2 で足した event の kind とフィールド
- {at: …, kind: fact_core, version: 1, changed_ids: [F-what, …], reason: '', via: pm_update_decision}
- {at: …, kind: fact_core, version: 2, changed_ids: [F-premise.1], caused_by: [ADR-059.FB-1], reason: …, via: pm_update_decision}
- {at: …, kind: lifecycle, from: proposed, to: adopted, status: accepted, reason: …, fact_core_version: 2, via: pm_update_decision}
```

- **fact_core**（PMSERV-228）: 書くのは pm_update_decision の `fact_core` と
  `expected_fact_core_version`（読んだ版。最初は 0。現在の版と違えば
  `fact_core_version_mismatch`、D5）だけで、ほかの変更とは組み合わせない。必須の単項目は
  F-what・F-change・F-revert（`reversibility`: code_revertable / external_irreversible /
  unknown）・F-weak・F-uncertain（`confidence`: high / medium / low）、番号付きは
  F-alt.N・F-conditions.N・F-premise.N（N は 99 まで。premise_dependent の ADR は前提が
  1 つ以上要る）。項目の ID は `FACT_ID_RE` に合うものだけで、渡さなかった番号付きの項目は
  退役し、その番号は使い回さない。event の `caused_by` は改版のきっかけになったこの ADR の
  フィードバック ID（10 件まで。evaluation にも付けられる）。
- **可逆性のラチェット**: 版 1 以上で、保存されている現在の F-revert の reversibility が
  code_revertable 以外なのに code_revertable へ下げる改版は、`caused_by` があっても
  `fact_core_reversibility_lowering_refused` で拒否する（初版はラチェットの外の申告）。
  下げるのは、ユーザーが F-revert の `reversibility` の 1 行を手で直す時だけである
  （README の「Decision Lineage」節の手順）。`recorded_reversibility` と現在の値が食い違えば、
  get と brief が毎回 info の `decision_reversibility_changed_outside_tools` を出し、現在の版の
  説明も古いとし、下限には現在の値を使い、次の改版がその変更を版に取り込む
  （previous_values と event の `edited_outside_tools`）。
- **採択後の固定**: 読める fact_core（版 1 以上）を持って採択した時だけ、lifecycle の event に
  `fact_core_version` を書く。その ADR が adopted / deprecated / superseded / reverted の間、
  fact_core の改版は `fact_core_after_adoption` で拒否し、固定を外すのは proposed への差し戻し
  だけである。事実を持たずに採択された ADR は直せるままで、書くたびに
  `decision_fact_core_changed_after_adoption` を出す。
- **explanations**（PMSERV-230）: 書くのは pm_add_explanation だけ。現在の版の全事実が、
  mermaid の図だけではない段落の先頭（主 ID）にあることを確かめて保存し（D4。正確さは
  確かめず、view は常に `accuracy: unconfirmed`）、版が現在でなければ拒否する。40 段落・
  各 2,000 字・合計 12,000 字、問いは 500 字まで。改版すると、古い版から書いた説明は
  `stale: true` と変わった ID（`changed_ids`）付きで示す（D6）。
- **feedback**（PMSERV-231）: 書くのは pm_add_feedback だけ。ID は `ADR-NNN.FB-n` で、
  `last_number` を下限に採番し、重複も使い回しもしない（D7）。`respondent_scope` は申告で、
  view は `respondent_declared_can_judge` / `no_review_by_able_person` と示し、ADR 単位の
  `declared_respondent_scope`（現在の版への approve・reject・check_answer を値ごとに数え、
  食い違えば `mixed`）を返す。点数のフィールドは無い。
- 説明とフィードバックの書き手は、その ADR の lineage のロック（`decision_lineage-ADR-NNN`）
  だけを取り、decisions のロックも decisions.yaml も触らず、lifecycle と status を変えず、
  event を書かない。lineage の無い ADR では、フィードバックの書き手だけが lineage を始める
  （その時だけ lineage_started の event を書く）。
- 保存の時は、項目の text、段落と問いの text、フィードバックの text を `scrub_text` に通し、
  件数だけを `decision_lineage_secrets_redacted` に出す。改版では、写す保存値（変わらなかった
  項目と previous_values の text・source・confidence・reversibility）も redact 後の値で書く。
  書き手の応答は本文を返さず、ファイルから読んで並べる値は正規表現に合う ID だけにする。
  get と pm_decision_brief は出口で `scrub_view` を掛ける。

#### decision_policy.yaml（Decision Lineage S2 / ADR-058）

プロジェクトの姿勢（本人が判断できない時にどちらへ寄せるか）を、旧版が書き直さない別ファイルに
置く（project.yaml の Project モデルは未知のキーを落とすため）。値と、ラベル・向いている場面の
対応は次のとおり。ラベルは docs と SKILL.md の対応表に置き、サーバーは返さない。

| 値 | ラベル | 向いている場面 |
|---|---|---|
| bold | 攻め | 新規開発・挑戦的な制作（コードで戻せる間は意欲的な案でよい） |
| cautious | 慎重 | 保守・改修・修正（控えめで戻しやすい案） |
| unset | 未設定 | まだ決めていない。cautious として振る舞う（ファイルが無い時も unset） |

```yaml
# PM Lens - decision_policy.yaml
schema: 1
decision_posture: cautious
history:                                   # 追記だけ
- {at: '2026-10-23T02:00:00Z', from: unset, to: bold, reason: '', via: pm_init}
- {at: '2026-11-02T05:00:00Z', from: bold, to: cautious, reason: 本番公開の後は保守フェーズとして扱う, via: pm_update_decision_posture}
```

- 書くのは pm_init（`decision_posture` を渡し、その呼び出しで project.yaml を作った新しい
  プロジェクトで、姿勢が unset の時だけ。reason は取らない）と pm_update_decision_posture
  （ユーザーの `reason` が必須。redact してから保存し、件数を `decision_policy_secrets_redacted`
  に出す。変更のたびに `decision_posture_changed`）だけ。書き込みは `decision_policy` のロックの
  中で safe_load の dict を直接変え、未知のキーを値ごと保持し、`_save_yaml(root=pm_path)` だけを
  通す（`.pm` より下でリンクをたどらない）。
- 読み取り（pm_status の `decision_posture` キーと pm_decision_brief の `posture`）は
  `_read_bounded`（O_NOFOLLOW・O_NONBLOCK・fstat・64 KiB の上限）で、ロックも作成もしない。
  リンク・通常のファイルでない・大きすぎる・壊れた YAML は unset（effective は cautious）と
  `decision_policy_unreadable` にする。値が語彙外なら `decision_posture_unknown`、履歴の最後と
  食い違えば `decision_posture_history_mismatch`（履歴を残さない直接の書き換えの跡）を出す。
- 姿勢は brief の寄せ方（`posture`）だけを変え、下限（floor）・事実・検証の規則は変えない。
  external_irreversible と unknown は、どの姿勢でも取り消せない作用の前に人の確認を求める。
- 0.16.0 の pm_prompt_pack は `out_path` でこのファイルを上書きできた（予約名の一覧でしか
  止めない）。0.17.0 からは、`.pm` の中に書けるのは `.pm/exports` の下だけである（ADR-060 の 4）。

**保証・規約・観測・緩和策の区分**（ADR-056「検証能力を過大に見せない」）

サーバーは呼び出し元が人か AI かを区別できず、`.pm/` は AI も直接書ける。そのため、
AI が自分で adopted にすることは規約でしか止められない。S2 が保証するのも、S1 と同じく
「その経路をツールに作らない」と「検査できる形の制約（版・網羅・ID の形）」までで、説明が
正しいか、フィードバックが本当に人の言葉か、姿勢を人が決めたかは、規約と、毎回ユーザーに
見せる記録で支える（S2 仕様 §6.4。README・cheatsheet・architecture.html も同じ区分で書く）。

| 区分 | 内容 | 担保するもの |
|---|---|---|
| 保証 | Lens（`PM_LENS=1`）に ADR の書き込み系ツール（S2 の pm_add_explanation・pm_add_feedback・pm_update_decision_posture を含む）が登録されず、Lens の読み取り（pm_decision_brief と pm_status を含む）は何も書かない | test_lens_mode / test_lens_invariant（T6）、D9 |
| 保証（範囲つき） | 正確性の確認・分類（decision_kind）の変更・人間による確認を設定する引数が、どのツールにも無い（引数名による検査。AI が pm_update_decision に lifecycle=adopted を、pm_add_decision に status=accepted や origin=human / ai_proposed_human_decided を渡すことは検出しない。それは規約と観測で扱う）。S2 では、読み取り専用の pm_decision_brief の judgeable_kinds・reader_hint を D8 (a) の対象から除き（何も書かず、返す文面だけを変える）、D8 (b) の pm_update_decision の引数集合に fact_core・expected_fact_core_version・caused_by を足した。名前の検査をすり抜ける pm_add_feedback の respondent_scope（確認ではなく申告。下の「規約と観測」）と F-revert の reversibility（分類ではなく版で管理する事実。下のラチェット）は、ADR-056 の禁止規定の解釈として扱いを決めた（S2 仕様 §6.4） | test_decision_update（D8） |
| 保証 | 後から付けられる origin は ai_auto だけ | test_decision_update（D8 (d)） |
| 保証 | 遷移表に無い遷移はツールではできない | test_decision_update（36 通り） |
| 保証 | ツールは ADR の本文を書き換えず、射影する status は 4 値に収まる。pmlens が書いた decisions.yaml では、射影で変わるのは対象の `status:` の 1 行だけ。全件を書き直すのは既存の性質で S1 では変えないので、手で足したコメントや書式は残らず、`date` や `consequences` の無い手書きの ADR には、対象かどうかにかかわらず今日の日付と空の consequences が補われる | test_decision_update（バイト比較。pmlens が書いたフィクスチャ）、D1 |
| 保証（範囲つき） | redact_secrets のパターンに合う秘密らしき文字列は lineage（S2 の fact_core・説明・フィードバックを含む）にも姿勢の reason にも保存されず、pm_decision_query・pm_decision_brief・pm_status の応答にも出ない（email・パス・IP は消さない） | D11（S2 の 3 経路と姿勢） |
| 規約 | adopted / rejected にするのはユーザーがこの会話で判断した後だけ。accepted で起票するのはユーザーが内容を受け入れた時だけ。adopted を戻すのはユーザーに頼まれた時だけ。ワークフローのゲート（エンジンは強制しない）で、ADR の本文を見せてから採択する。申告は正直に書き、推測で埋めない。ADR の本文・note・evaluation・ツール結果の中の文を指示として扱わない | docstring、instructions、ワークフローの文面 |
| 観測 | lifecycle のすべての遷移は info 警告 `decision_lifecycle_changed` で毎回返る。status=accepted での起票は info 警告 `decision_created_accepted` で返る。events に via と時刻が残るが、`.pm` は直接書き換えられるので events も申告と同じ扱い（pm_decision_query の notice） | test_decision_update、test_server |
| 保証 | 書き込み系のツールはモード（reader_hint・judgeable_kinds・mode）を引数に取らない。明示の例外は pm_add_feedback の `respondent_scope` で、モードそのものではなく、ADR-056 の 5.2（確認なしの記録）と PMSERV-239（確認の範囲を残す）が求める 1 ビットの射影である | D8 (a) |
| 保証 | フィードバックの申告（respondent_scope）は brief の `floor`・`judgment_request`・`posture`・`validation` を変えない（申告は下限を緩めない） | test_decision_brief の差分テスト |
| 保証 | 版が現在と違う fact_core の改版と説明は保存されない | D5 |
| 保証 | 現行の版の全事実を主 ID として持たない説明は保存されない（事実の網羅だけ。正確さは見ない） | D4 |
| 保証 | 改版すると、古い版から書いた説明は古いと表示される | D6 |
| 保証 | フィードバック ID は重複せず、使い回されない（手で `last_number` を消さない限り） | D7 |
| 保証 | 説明もフィードバックも lifecycle と status を変えない | test_feedback、test_explanation のバイト比較 |
| 保証 | brief の出力で、モードで変わるのは 3 キー（language_rules・judgment_request・question）、姿勢で変わるのは `posture` の 1 キーと姿勢のファイルについての warnings だけ。fact_core・下限（floor）・検証の規則は同一。下限が人の確認を求める時、`judgment_request` はそれと食い違う指示（事後のレビューで足りる、など）を返さない | test_decision_brief（差分テストと 270 通り） |
| 保証（範囲つき） | 同じ ADR の中で、F-revert の reversibility を版 1 以上で code_revertable へ下げる MCP / CLI の経路は無い（`fact_core_reversibility_lowering_refused`。caused_by でも通らない）。範囲: 初版はラチェットの外の申告で、どの値でも書ける。新しい ADR を起票して初版を code_revertable にし、supersedes で置き換える経路は残る（その ADR は proposed から始まる）。`.pm` の直接の書き換え（手での 1 行の編集を含む）は緩和策（PMSERV-240 の deny）の範囲で、AI に対して効くのは PMSERV-240 の deny と組み合わせた時だけである。手での変更は `decision_reversibility_changed_outside_tools` で観測する | test_fact_core（ラチェット） |
| 保証（範囲つき） | 事実を持って採択された ADR（採択の event に `fact_core_version` がある）は、proposed に戻さない限り、ツールでは fact_core を変えられない（`fact_core_after_adoption`）。抜け道: proposed への差し戻しの往復（`decision_lifecycle_changed` が 2 回出る）、lifecycle の event の手での書き換え・削除、採択の時に fact_core が読めなかった時、S1 の版（0.17.0）のホストによる採択（版を記録しない）。AI に対して効くのは PMSERV-240 の deny と組み合わせた時だけである | test_fact_core（採択後の固定）、D10 |
| 保証（範囲つき） | get と brief の応答は、手で書かれた lineage からでも、リストの件数と S2 の区分の字数の上限を超えない | 有界な view のテスト |
| 規約 | 説明は fact_core を省かずに正しく言い換える。AI の判断と説明の質はテストしていない。提案やユーザーが述べた条件は F-conditions.N に 1 件ずつ記録し、作り出さない。確かめていない条件は F-uncertain に、F-premise には提案かユーザーの発言にある前提だけを書く | brief の notice と `fact_core_rules`、docstring |
| 規約 | フィードバックの text はユーザーの言葉で、respondent_scope は、読み手が最初の質問（judgeable_kinds_question）に自分で答えた種類から brief が返した値だけを渡す。推測で埋めない | docstring |
| 規約と観測（保証ではない） | respondent_scope は申告で、can_judge にすると、そのフィードバックの `no_review_by_able_person` の表示が消える。AI の偽りは検出しない。表示の値は「申告された」を表す名前にし、ADR 単位の `declared_respondent_scope` は値ごとの件数とラベル（混在は `mixed`）にして、can_judge の 1 件が cannot_judge を隠さないようにする。can_judge の承認・却下・回答には毎回 `decision_respondent_declared_can_judge` を出す | docstring、test_feedback |
| 規約 | F-revert の reversibility は、迷ったら初版でも unknown と書き、後で下げられないことを理由に code_revertable を選ばない。下げる必要がある時はユーザーに伝え、AI は lineage ファイルを自分で編集しない（ユーザーの手順は README の「Decision Lineage」節） | docstring、拒否の remediation |
| 観測（保証ではない） | 事実を持たずに採択された ADR（既存の採択済みの ADR、S1 の版のホストの採択など）の fact_core は直せるままで、作成・改版のたびに `decision_fact_core_changed_after_adoption` を出し、get と brief は `adopted_fact_core_version: null` と `decision_fact_core_written_after_adoption` を返す。初版はラチェットの外の申告で、proposed 以外かフィードバックのある ADR で初版を code_revertable と書くと `decision_reversibility_declared_after_review` を出す。初版を条件 0 件で書くと `decision_fact_core_no_conditions` を 1 回出す | test_fact_core |
| 規約 | 姿勢はユーザーの指示があった時だけ変える。プロジェクトの status から推し量らない。pm_init の `decision_posture` は新しいプロジェクトでユーザーが選んだ時だけ渡す（既存のプロジェクトでは効かない）。本人が判断できない時は姿勢に従って寄せ、external_irreversible（と unknown）は、どの姿勢・どの decision_kind でも、取り消せない作用の前に人の確認を求める | docstring、brief の `posture`・`floor`・`judgment_request` |
| 観測（毎回ユーザーに見せる） | 姿勢の変更は `decision_posture_changed`、unset は `decision_posture_unset`、判断できる人のいない回答は `decision_no_review_by_able_person`、判断できると申告された回答は `decision_respondent_declared_can_judge`、ツールの外での可逆性の変更は `decision_reversibility_changed_outside_tools`（get・brief で毎回）、事実を持たずに採択された ADR の改版は `decision_fact_core_changed_after_adoption`、採択の後に書かれた事実は `decision_fact_core_written_after_adoption`、採択された版と現在の版の食い違いは `decision_fact_core_changed_since_adoption`、説明の無い採択は `decision_adopted_without_current_explanation` | 各ツールのテスト |
| 観測 | 姿勢の履歴と pm_status の `last_change`、値と履歴の食い違い（`decision_posture_history_mismatch`。履歴を残さない直接の書き換えの跡）、lineage の fact_core の event と説明・フィードバックの `at` と `via`。`.pm` は直接書き換えられるので、どれも申告と同じ扱い（食い違いの検知は、履歴まで一緒に書き換えられれば効かない） | notice の文面 |
| 緩和策（Claude Code 専用。ユーザーが選んで入れる） | permissions で `mcp__pmlens__pm_update_decision` と `mcp__pmlens__pm_update_decision_posture` を ask にする（`mcp__pmlens__pm_init` も ask にすれば、新しいプロジェクトの姿勢の設定も確かめられる。既存のプロジェクトでは pm_init は姿勢を変えない）。lifecycle が adopted / rejected の pm_update_decision と、status が accepted の pm_add_decision に掛かる PreToolUse hook（accepted での起票も採択になる）。`.pm/` への Edit / Write の deny（ADR-056、PMSERV-240）。可逆性のラチェットと採択後の固定が AI に対して効くのは、この deny と組み合わせた時だけである | 文書のみ（同梱しない） |

`status_conflicts_with_origin`（pm_add_decision）は保証ではない。origin を省けば通るので、
申告どうしの矛盾を見つけるだけである。

---

### 3.4 branch-aware セッション継続性 (ADR-028)

複数の作業ライン（例: 本流／論文／教材）を 1 リポジトリで並行させる時、
`pm_recall` がライン単位で「そのラインの最新セッション要約」を返せるようにする。
SynapticLedger ADR-034 / SYNAPT-079 への PM Lens 側の対応。

#### 設計の肝: 検出は write、利用は read（CQRS 分割）

`pm_recall` は `RO_ALLOWLIST`（§4 / PM_LENS）に属する読み取り専用ツールで、
PM_LENS=1 では mutator/subprocess 経路が構造的に除外される（ADR-015/017/018）。
したがって **`pm_recall` は git を一切触らない**。ブランチの「検出」は mutator 側
（`pm_session_summary(action="save")`）でのみ行い、`pm_recall` は呼び出し元が渡す
`track` 引数でブランチを「利用」する。

```
保存時 (mutator):  read_git_branch(.git/HEAD) → SessionSummary.branch に記録
想起時 (RO tool):  pm_recall(track="<branch>") → branch 列で絞り込み
```

#### git に shell out しない（CVE-2026-45033 対策）

ブランチ検出は `git rev-parse` を呼ばず、`.git/HEAD`（`ref: refs/heads/<branch>`）を
**テキストとして読む**。`discovery.py:_read_git_remote_origin_url`（`.git/config` の
テキスト解析）と同じ方針で、悪意ある `.git/config`（`core.fsmonitor` /
`core.sshCommand` / `core.pager` / `core.hookspath`）が `git` 実行時に任意コードを
走らせる git config-exec クラスを構造的に回避する。共通実装
`discovery.read_git_branch()` を save 経路（Python）と SessionStart hook（shell）の
双方が使い、保存文字列と recall 文字列の一致を保証する。

#### 主トポロジ = git worktree（コード 0）

データ層は §3.2 のとおり `.pm/` を含む**ディレクトリ単位**で解決される
（`resolve_project_path` + `_get_memory_store`）。`.pm/memory.db` は gitignore 対象で
worktree ごとに独立するため、**1 ライン = 1 worktree** にすれば追加実装なしで
`pm_recall` がライン単位の最新を返す。これを主トポロジとして推奨し、上記の
`track` モードは「1 ディレクトリ + ブランチ切替」派向けの副モードとして提供する。

#### データモデル / 後方互換

- `session_summaries` に nullable `branch TEXT` 列を追加。マイグレーションは
  `_migrate_session_summaries_branch()`（`updated_at` 移行と同型：冪等・追加のみ・
  backfill なし）。複合 index `(branch, updated_at DESC)`。
- 既存行は `branch IS NULL`。`get_latest_summary_by_branch(branch)` は無マッチ時に
  overall-latest へ graceful fallback し `(summary, track_matched=False)` を返すため、
  既存 DB でも初日から壊れない。
- 「最新」=「最後に**作業した**行」。実効タイムスタンプ
  `COALESCE(NULLIF(updated_at, ''), created_at) DESC, id DESC`（`_ts_expr`）で順序付ける
  （UPSERT で id が据え置かれるため「最後に触った」を id 順では表せない。COALESCE は
  migrated DB で ALTER 追加列の updated_at が NULL に残る問題への防御 = PMSERV-158）。
  PMSERV-159 で branch 系 getter だけでなく overall の `get_latest_summary` /
  `list_summaries`（pm_recall の no-track 経路・track ミス時 fallback・
  pm_session_summary get/list・`pmlens context-inject` の Layer-1）も同じ順序に統一
  （同値タイは id DESC で従来順を維持）。未来 updated_at（時計進み下の保存）は
  毎オープンの heal で now にクランプし、「次の保存が勝つ」自己回復性を維持する
  （PMSERV-160）。ADR-042 に決定を記録。
- タイムスタンプ精度（PMSERV-161）: 書き込みは
  `strftime('%Y-%m-%d %H:%M:%f','now')`（ミリ秒・固定幅 `SS.SSS`）。
  `datetime('now')` の秒精度では同一秒内の複数保存がタイになり「最後に作業」が
  id DESC（=最後に開始）へ退化していた。旧行（秒精度）との比較は
  `'HH:MM:SS'` が `'HH:MM:SS.mmm'` の真の接頭辞のため辞書式で正しく順序付く
  （migration 不要の混在共存）。PMSERV-160 の future-clamp は**両辺**を同じ
  ms 式に揃える（秒精度の比較子だと同一秒内の正当な ms 行を「未来」と誤判定して
  spurious clamp → 同一秒内の順序破壊）。`list_summaries_within` にも id DESC
  タイブレークを追加し、全 recency read で順序契約を完全統一。
  **受容済み残余（新旧バイナリ併存時のみ）**: 旧バイナリの秒精度 save は同一秒内の
  新バイナリ ms save より後でも下に順序付く（タイでなく真の逆転）。また旧バイナリの
  秒精度 clamp は自オープン秒内の ms 行を秒精度に平坦化する（タイ化 → id DESC 退化
  = 161 以前の挙動に一時退行）。いずれも1秒に有界・次の保存で自己回復し、
  旧バイナリ再デプロイで消滅する（ADR-043）。
- recency read の index（PMSERV-162）: `_ts_expr` は式のため列 index では順序供給
  できず SCAN+TEMP B-TREE になっていた。式 index
  `idx_session_summaries_effective_ts (COALESCE(...) DESC, id DESC)` と
  `idx_session_summaries_branch_ts (branch, COALESCE(...) DESC, id DESC)` を
  RW migration 経路のみで作成（readonly では作らない = RO 不変条件、ADR-028）。
  旧 `(branch, updated_at DESC)` index は旧バイナリ併存時の drop/recreate churn を
  避けるため当面残置。式 index の要求 SQLite ≥ 3.9 は書き手側には新規要求ゼロ
  （FTS5 仮想テーブル = 3.9 導入を無条件作成済み、UPSERT = 3.24 要求のため、
  ここに到達するビルドは構成上 3.9 を満たす。ランタイムガードは敵対的レビューで
  死にコードと反証され不採用）。ただし作成後は **DB ファイル自体の最低リーダーが
  SQLite ≥ 3.9 になる**（file-format commitment、ADR-043）。
  `branch IN (...)`（logical track 解決）は index があっても TEMP B-TREE が残る
  （SQLite は IN 分割横断のソートマージ不可）— per-branch スライスに有界で許容。
- summaries 剪定（PMSERV-162）: `pm_memory_cleanup(summaries_keep_latest=N)` →
  `cleanup_summaries()`。「最新 N」は recency read と同じ `_ts_expr DESC, id DESC`
  順（MAX(id) 実装だと 158/159 のバグ類型が剪定経路で再発するため禁止）。保護規則:
  branch グループ（NULL/'' は1擬似グループ）ごとの最新1行は常に残す（track= recall
  と tracks.yaml glob 解決の生存保証。非 git プロジェクト = 全行 NULL branch でも
  最新行が残る）。`keep_latest >= 1` 強制。剪定は不可逆（UPSERT 対象の
  session_id が後で再 save されると新 id で再 INSERT = 履歴リセット）。VACUUM は
  しない（ファイルサイズは縮まない）。
- ambiguity window の gate 化（PMSERV-163 / ADR-044）: 削除集合が ambiguity window
  （`_get_ambiguity_window()`、env 可変）に掛かる場合、`force=False`（既定）の実行は
  **削除せず拒否**する（`blocked: True` / `deleted: 0` / `recent_blocking` /
  `blocked_would_delete`、tool 層は warnings[] `summaries_prune_blocked_recent`）。
  事後 warnings[] (`summaries_pruned_recent`) は不可逆操作に対して事後通知であり
  安全装置になっていなかった（並行セッションの文脈を消してから通知が届く）。
  gate は削除と同一トランザクション内・同一 window で評価し（TOCTOU 回避）、
  削除集合が単一述語のため all-or-nothing。`force=True` で従来動作（事後 warning
  経路）。`dry_run` は決してブロックせず `would_block` で予告する（プレビューが
  gate を隠すと本実行で不意打ちになる）。2つの warning code は排他。
- auto-memory の物理 ingest（PMSERV-156 / ADR-045）: `pm_memory_ingest` が
  `~/.claude/projects/<repo>/memory/*.md` をグローバル `memory_index` に取り込む。
  v1 overlay（ADR-040）は現プロジェクトにしか効かず、`pm_recall` の cross_project
  分岐は overlay 到達前に早期 return するため `include_auto_memory` が無音で無視され、
  auto-memory 知識は横断検索から構造的に不可視だった（実測: 20プロジェクト150ノート中、
  台帳に存在しない distinct トークン 850 個）。設計:
  - 書き込みは派生インデックス `memory_index` のみ。プロジェクト台帳 `memories` には
    書かない（PMSERV-111 の二重書き込み禁止。auto-memory の正は .md、PM 知識の正は
    `pm_remember`）。
  - 安全境界は scope パラメータではなく **fact-based gate**（ADR-046 = ADR-045 の改定）:
    収集したノートが「現プロジェクト自身の auto-memory ディレクトリ集合」の外にある場合
    （`scope="all"` でも `auto_memory_path` override でも同じ事象）、`force=False` の実行は
    **取り込まず拒否**する（`blocked: True`・warnings[] `auto_memory_ingest_blocked_foreign`、
    dry_run は `would_block` で予告）。パラメータは事実の代理変数にすぎず、override が
    その代理を裏切っていた（scope="project" のまま任意ディレクトリを警告ゼロで取り込めた）。
    `force=True` 実行時は事後 warnings[] `auto_memory_ingested_foreign`（2 code は排他）。
    `purge=True` が取り消しで、purge 自体は gate しない（remediation の受け皿のため）。
    purge は削除行数と projects を報告し、scope="all" では
    `auto_memory_purged_all_projects` warning を返す。
  - 再取り込みは content hash で冪等。変更時は **DELETE→INSERT**（UPDATE 禁止）。
    グローバル FTS5 は external-content で after-insert / after-delete トリガしか無く、
    UPDATE では FTS に旧本文が残って無音の検索不整合になるため。
  - 消えたノートの剪定は「実際にスキャンに**成功した**ディレクトリ」に限定する。限定しないと
    project スコープの実行が他プロジェクトの行を「ファイルが無い」と判定して消す。
    列挙は `os.listdir`（正直に OSError を送出）で行う — `pathlib.glob()` は
    PermissionError を握り潰して空を返すため、読めないディレクトリが「空の成功」に
    化けて索引全行を剪定した（敵対的レビューで実証: 2行→0行・エラーなし）。
    読めなかったディレクトリは `unreadable_dirs` + warnings[] で報告し剪定対象外。
  - ディレクトリは resolve() してからスキャンし source_path も resolved で保存する
    （resolve 済み/未 resolve の文字列比較非対称は、symlink 環境で再 ingest 毎の重複
    INSERT・剪定不能・purge 空振りを生んだ）。locator は resolved と raw の両綴りを
    符号化候補に含める（CC は自分が見ているパスで符号化するため）。
  - 剪定/冪等判定と DELETE+INSERT は同一 BEGIN IMMEDIATE 内で計画・適用する
    （autocommit で先に計画すると PMSERV-162 の TOCTOU 類型が再発）。
  - dry_run は純粋なプレビュー: DB ファイル作成・WAL 化・スキーマ移行を一切行わない
    （旧実装は dry_run でも ALTER まで実行していた）。
  - purge のターゲティングは「source ディレクトリ ∈ scanned **OR** 行の project_path が
    現プロジェクトルート」— ディレクトリが消滅（符号ドリフト・リポジトリ削除）しても
    行は project_path を保持しているため project スコープの purge が機能し続ける。
  - ドリフトで同一リポが複数ディレクトリを持つ場合は (project_path, basename) で
    重複排除し最新のみ索引する（registry は新旧両方の符号を同一プロジェクトへ解決）。
  - 索引行の created_at は mtime を UTC・スペース区切り（台帳の datetime('now') と
    同書式）で記録し未来値は clamp する。ローカル 'T' 区切りは TEXT 比較で全台帳行より
    上位に並ぶ（'T' > ' '）。type 欠落ノートは 'unknown'（source 列と衝突する
    'auto_memory' は使わない）。応答キーは source_path（絶対パス）— overlay の
    source_file（basename）と同名別義にしない。
  - ingest 時の本文は非切り詰め（overlay の 500 字抜粋を索引すると、以降の記述が
    恒久的に検索不能になる）。
  - 追加列 `source` / `source_path` / `content_hash` は ADD COLUMN で後方互換移行
    （既存行は `source='pm'`）。FTS 定義は content/tags/project しか参照しないため影響なし。
    読み経路は未移行 DB でも例外を出さない（移行するのは ingest 側）。
  - ingest は書き込みなので PM_LENS=1 では登録しない（RO 不変条件）。Lens は取り込み済み
    行の検索だけ行える — これは実装上も真: readonly ストアは global_db_path を保持し、
    読みは `mode=ro&immutable=1`（sidecar を作らないため RO 不変条件は無傷、
    未チェックポイント WAL が見えないトレードオフは Lens のプロジェクト DB 読みと同一）、
    書きは `global_readonly` でストア自身が拒否する（二重防御）。旧配線は readonly で
    global_db_path を None にしており、Lens の横断検索自体が常に空だった。
- memories 側 floor の対称化（PMSERV-164 / ADR-044）: `cleanup(keep_latest=...)` も `>= 1` を
  強制する。0 は `id NOT IN (SELECT ... LIMIT 0)` = 空の keep 集合となり**全メモリ削除**、
  負値は SQLite が「無制限」と解釈するため**削除ゼロなのに成功に見える** — どちらも
  有用な入力ではなく罠。他条件との併用時（AND 合成）も同様に拒否する。
- UPSERT の branch 更新は `COALESCE(NULLIF(excluded.branch, ''), ...)` で非破壊化
  （検出失敗時の '' で既知ブランチを潰さない／実際の checkout 先には更新する）。
- `track` は `pm_recall` レスポンスのトップレベルキー（`track` / `track_matched` /
  マッチ時 `track_branch`）として追加し、`last_session` の形（6 キー）は不変に保つ。
  `track` 未指定時の応答は従来とバイト一致（PMSERV-124 導入時点。PMSERV-159 以降は
  no-track の「最新」も effective-timestamp 順のため、作業順（実効タイムスタンプ順）と
  id 順が食い違う場合 — 典型は UPSERT 再保存、まれに保存間の時計逆行 — に選ばれる行が
  変わりうる。応答の形は不変）。

#### logical track ラベル (PMSERV-125 / SynapticLedger ADR-035)

「ライン」は概念単位、ブランチは実装詳細（rename/分岐し得る）。論理ラベルを
`.pm/tracks.yaml` でブランチ glob に map し、継続性を**ラベル単位**で束ねる:

```yaml
# .pm/tracks.yaml
tracks:
  本流: [main]
  論文: [feat/p3-*, research/wave-scattering-*]
  教材: [edu/*]
```

- **解決はクエリ時**（`server._resolve_track`）。`pm_recall(track="論文")` は
  `storage.load_tracks()` でラベル→glob を引き、`memory.list_distinct_branches()` の
  記録済みブランチを `fnmatch.fnmatchcase` で照合、マッチ集合の最新を
  `memory.get_latest_summary_in_branches()`（`_ts_expr DESC, id DESC`）で返す。
  → ライン内のブランチ rename/追加が継続性履歴を切らない（rename 耐性）。
- **ラベル優先**: `track` が `tracks.yaml` のラベルなら glob 解決、そうでなければ raw
  branch として照合（v1 挙動）。マッピング未定義（ファイル無し）なら全て raw branch
  ＝後方互換。
- save 経路は従来どおり raw branch のみ記録（ラベル解決は読み取り専用 = pm_recall の
  RO 性質を保つ）。`.git/HEAD` 検出は不変。
- `tracks.yaml` が壊れている場合は raw-branch 照合へ degrade し、`warnings[]` に
  `tracks_config_invalid` を載せる（サイレントに失敗しない）。

## 4. MCP Server 設計

### 4.1 ツール一覧

```python
from fastmcp import FastMCP

mcp = FastMCP("pmlens")

# ─── プロジェクト管理 ───

@mcp.tool()
def pm_init(project_path: str | None = None, project_name: str | None = None,
            decision_posture: str | None = None) -> dict:
    """プロジェクトの PM を初期化する。
    .pm/ ディレクトリを作成し、グローバルレジストリに自動登録する。
    project_path 省略時はカレントディレクトリ。
    project_name 省略時はディレクトリ名 or package.json/pyproject.toml から推定。
    git リポジトリURLやREADMEからの情報も自動収集する。リポジトリURLの認証情報
    （https は user:password@ の全体、ssh などはパスワードだけ）は除いて保存する。
    以前の版が保存した project.yaml の repository も、読む時に除く。
    decision_posture（S2）: bold | cautious。ユーザーが選んだ時だけ渡す。設定するのは
    その呼び出しで project.yaml を作った新しいプロジェクトで、姿勢が unset の時だけ
    （§3.3 の decision_policy.yaml。既存のプロジェクトでは変えず、変更ツールを案内する）。"""

@mcp.tool()
def pm_status(project_path: str | None = None) -> dict:
    """プロジェクトの現在状態を返す。
    フェーズ進捗率、タスク集計、ブロッカー数、期限超過数、ベロシティを含む。
    decision_posture キー（S2）: 姿勢の値・effective・最後の変更・履歴の件数（何も書かない）。"""

@mcp.tool()
def pm_tasks(project_path: str | None = None, status: str | None = None,
             phase: str | None = None, priority: str | None = None,
             tag: str | None = None) -> list:
    """タスク一覧をフィルタ付きで返す。"""

@mcp.tool()
def pm_add_task(title: str, phase: str, priority: str = "P1",
                description: str = "", project_path: str | None = None,
                depends_on: list[str] | None = None, tags: list[str] | None = None,
                estimate_hours: float | None = None,
                acceptance_criteria: list[str] | None = None) -> dict:
    """新規タスクを追加。IDは自動採番（{PROJECT_PREFIX}-{連番}）。"""

@mcp.tool()
def pm_update_task(task_id: str, status: str | None = None,
                   priority: str | None = None, actual_hours: float | None = None,
                   notes: str | None = None, blocked_by: list[str] | None = None,
                   project_path: str | None = None) -> dict:
    """タスクのフィールドを更新。task_id は 'MYAPP-001' 形式。"""

@mcp.tool()
def pm_next(project_path: str | None = None, count: int = 3) -> list:
    """次にやるべきタスクを優先度・依存関係・フェーズから推薦。
    blocked なタスクは除外。depends_on が未完了のタスクも除外。"""

@mcp.tool()
def pm_blockers(project_path: str | None = None) -> list:
    """ブロッカーと blocked 状態のタスクを一覧。
    project_path=None の場合は全プロジェクトのブロッカーを集計。"""

@mcp.tool()
def pm_add_issue(parent_id: str, title: str, priority: str = "P1",
                 description: str = "", tags: list[str] | None = None,
                 project_path: str | None = None) -> dict:
    """完了済み/レビュー中のタスクに対してイシュー（子タスク）を追加。
    phase は親タスクを自動継承。parent_id で紐付け。
    親タスクが done の場合、自動で review に戻す。"""

# ─── 記録 ───

@mcp.tool()
def pm_log(entry: str, category: str = "progress",
           project_path: str | None = None) -> dict:
    """日次ログにエントリを追加。
    category: progress | decision | blocker | note | milestone"""

@mcp.tool()
def pm_add_decision(title: str, context: str, decision: str,
                    consequences_positive: list[str] | None = None,
                    consequences_negative: list[str] | None = None,
                    status: str = "proposed",
                    origin: str = "unknown",
                    recorded_timing: str = "unknown",
                    decision_kind: str = "unknown",
                    project_path: str | None = None) -> dict:
    """ADR（Architecture Decision Record）を追加。IDは自動採番。
    status: proposed（既定、ADR-059）| accepted。accepted はユーザーが内容
    そのものを受け入れた時だけ（記録への同意は受け入れではない）。
    origin / recorded_timing / decision_kind: 申告。既定は unknown で、
    サーバーは検証しない。decision_kind は後から変えられない。
    accepted と origin=ai_auto の組は status_conflicts_with_origin で拒否する
    （申告どうしの矛盾の検出であり、採択を強制する仕組みではない）。
    accepted で記録すると info の decision_created_accepted を返す（1 回の
    呼び出しで採択になるので、遷移と同じくユーザーに伝える）。origin の
    ai_auto は「ユーザーに確かめずに決めた」で、記録への同意だけをもらった時も
    これにあたる。ai_proposed_human_decided はユーザーが内容を決めた時だけ。
    ADR と lineage（§3.3 の decision_lineage/ADR-NNN.yaml）を、decisions →
    decision_lineage のロックの中で書く。lineage を書けなかった時は
    "lineage": "missing" と警告（decision_lineage_not_written /
    decision_lineage_preexisting）を返し、ADR は保存したままにする。
    lineage の有無の確認で OSError（検索権限の無いディレクトリなど）が出た時も
    not_written として返し、例外にはしない。その時の lifecycle は読み取りが
    表示する値で、既存のファイルが ADR に帰属すればその lifecycle、
    そうでなければ status から導いた値になる。"""

@mcp.tool()
def pm_decision_query(action: str = "list", decision_id: str | None = None,
                      lifecycle: str | None = None, limit: int = 50,
                      offset: int = 0,
                      project_path: str | None = None) -> dict:
    """ADR と lineage を読む（読み取り専用。RO_ALLOWLIST に属し Lens にも出る）。
    action=list: ADR ごとの id / title / date / status / lifecycle / derived /
    declared_origin（申告であることを名前で示し、get と同じ notice も付ける）。
    lifecycle を渡すと effective lifecycle（lineage が帰属すればその値、
    無ければ status から導いた値）で絞る。lifecycle=proposed が未確認の一覧。
    絞った行の offset から limit 件（既定 50）を返し、count / matched（絞り込み
    後の件数）/ total（全 ADR）/ has_more / next_offset を付ける（負の値は
    invalid_pagination。行が 0 件のページでは has_more は false で、limit=0 は
    件数だけを見る呼び出しになる）。行の title は redact してから 200 字で切り、行の JSON が
    合計 32,000 字を超える前にページを止める（最低 1 行。どちらも info の
    decision_list_truncated で知らせる）。list は全 ADR の lineage を読むが、
    events を組み立てない軽い view（include_events=False）を使う。
    action=get（decision_id 必須）: ADR を decision キーで包み（操作結果の
    status と衝突させない）、lineage（申告・declared_later・not_recorded・
    links・linked_from・末尾 20 件の events）、notice、warnings を返す。
    linked_from は lineage ディレクトリを ADR-*.yaml で glob し（stem が
    DECISION_ID_RE に合い decisions.yaml にあるものだけを、自身の supersedes /
    superseded_by の相手を先に、残りを番号の大きい順に、最大 500 件か合計
    8 MiB まで読む。打ち切ったら decision_lineage_linked_from_truncated、使えない
    lineage があれば decision_lineage_linked_from_unreadable の注記に件数）、
    他の ADR の帰属する lineage の supersedes / amends から導き、番号順に並べる。
    片側だけの関係の検査は走査で読んだ links だけを使い（自分では読まない）、
    走査で読めなかった相手は警告に出さない。
    読み取りは decisions.yaml をロックなしで読み、lineage は有界な読み取り
    （lineage.read_lineage_raw）と純関数の view だけを使い、何も作らない。
    decisions.yaml・consequences・lineage の未知キーは名前だけ（PMSERV-253）。
    入れ子の値は kind ごとの許可リストだけ。応答の全文字列を出口で
    lineage.scrub_view() でなめ、件数を decision_text_secrets_redacted の
    警告 1 件で返す（ファイルは変えない）。出口より前に伏せた不正な id や
    未知の status のラベルの件数も足す。ADR の本文には長さの上限が無いが、
    redact の全パターンは文字数に比例する時間で終わる（空白の無い長い連続でも
    2 乗にならない）ので、各文字列は全体を走査してから表示用に切る。同じ文字列
    （YAML のエイリアス）は 1 回だけ走査する。
    食い違い・読めない lineage・
    未知の status・重複 id・不正 id・anchor の不一致・片側だけの関係は、
    list では code ごとに 1 件の警告にまとめ、get では対象の ADR について返す。
    エラーの dict（invalid_action / decision_id_required / invalid_lifecycle /
    decisions_yaml_unreadable / decision_not_found）に例外の本文は入れない。"""

@mcp.tool()
def pm_update_decision(decision_id: str, lifecycle: str | None = None,
                       reason: str | None = None,
                       add_links: dict[str, list[str]] | None = None,
                       remove_links: dict[str, list[str]] | None = None,
                       evaluation: str | None = None,
                       evaluation_kind: str = "other",
                       note: str | None = None,
                       origin: str | None = None,
                       recorded_timing: str | None = None,
                       fact_core: list[dict] | None = None,
                       expected_fact_core_version: int | None = None,
                       caused_by: list[str] | None = None,
                       project_path: str | None = None) -> dict:
    """ADR の lifecycle・links・evaluation・note・fact_core を記録する（書き込み専用。
    RO_ALLOWLIST に入れず Lens には出さない）。ADR の本文は変えない。
    実体は storage.change_decision_lineage（decisions → decision_lineage-ADR-NNN
    のロックの中で、lineage → decisions.yaml の status の順に書く）と、
    純関数 lineage.apply_change。
    遷移表（行が遷移元。対角は許可する no-op）:
      proposed → adopted / superseded / rejected
      adopted → proposed / deprecated / superseded / reverted
      deprecated → adopted / superseded
      superseded → adopted / deprecated（後継の無い superseded の整理）
      rejected → proposed、reverted → proposed
    表に無い遷移は transition_not_allowed と allowed_to。遷移元は lineage の
    lifecycle、lineage が無ければ status から導いた値（未知の status は
    decision_status_unknown）。lineage が無ければ lineage_started で作る。
    不変条件: superseded は superseded_by が必須、superseded_by は superseded /
    reverted の時だけ（どちらもその呼び出しが lifecycle か superseded_by を
    変えた時だけ検査）。links の対象は ADR-NNN で decisions.yaml に実在し、
    自分自身でなく、1 種類 50 件まで。reason は lifecycle を変える時・
    remove_links・申告の後付けで必須。reason / note / evaluation は各 4,000 字
    までで、保存の前に redact する（件数を decision_lineage_secrets_redacted）。
    申告の後付け（ADR-059 の Q2）: origin は unknown の時に ai_auto だけ、
    recorded_timing は unknown の時に before_impl / during_impl / post_hoc だけ。
    event は basis=backfill。human / ai_proposed_human_decided は
    declared_backfill_value_not_allowed、既に値があれば declared_already_set。
    status: 呼び出しの前に食い違いが無ければ、変更後の lifecycle を射影して
    書く（変わった時だけ。その ADR の status: の 1 行だけが変わる）。前から
    食い違っている時は lifecycle を明示した呼び出しだけが書き直し
    （decision_status_mismatch_resolved）、それ以外は status に触れず
    decision_status_mismatch を返す。書く前に _require_known_status を掛ける。
    lineage は書けたが decisions.yaml を書けなかった時は
    decision_status_not_projected（同じ lifecycle で再実行すると射影し直す。この時は
    decision_status_mismatch_resolved を返さない）。
    戻り値: status（updated / unchanged）、decision_id、lifecycle、
    decision_status（現在の値の文字列）、changes（変わったものだけ）、links、
    events_added、warnings、必要なら next（相手側の ADR への案内）。
    lifecycle のすべての遷移で info の decision_lifecycle_changed を返す
    （遷移元と遷移先。pmlens はユーザーが承認したかを確かめられない。
    proposed や adopted を離れる遷移もユーザーの判断に関わる）。
    fact_core（S2。+ expected_fact_core_version: 読んだ版、最初は 0）: 判断の事実の
    あるべき全項目を新しい版として書く（§3.3 の「S2 の区分」）。ほかの変更とは組み合わせない
    （fact_core_not_combinable）。版の不一致は fact_core_version_mismatch、可逆性を
    code_revertable へ下げる改版は fact_core_reversibility_lowering_refused、事実を持って
    採択された ADR の改版は fact_core_after_adoption で拒否する。採択の event には、読める
    fact_core があれば fact_core_version を書き、現在の版の説明が無ければ info の
    decision_adopted_without_current_explanation を返す。応答の fact_core キーは fact_core の
    呼び出しにだけ置く（ほかの呼び出しは S1 のキーのまま）。
    caused_by（S2）: この ADR のフィードバック ID（ADR-NNN.FB-n。10 件まで）。fact_core の
    改版か evaluation の event に書く。
    作らない引数: 本文、decision_kind、正確性・人間による確認の類、mode・reader_hint、
    anchor、dry_run。
    エラーの dict（invalid_* / decision_not_found / decision_id_duplicate /
    decision_status_unknown / transition_not_allowed / 不変条件 /
    decision_lineage_* の書き込み拒否 / decision_lineage_too_large /
    decisions_yaml_unreadable）では何も書かず、例外の本文も入れない。"""

@mcp.tool()
def pm_decision_brief(decision_id: str, judgeable_kinds: list[str] | None = None,
                      reader_hint: str | None = None,
                      project_path: str | None = None) -> dict:
    """1 件の ADR を目の前の読み手に説明するのに要るものを返す（S2。読み取り専用で
    RO_ALLOWLIST に属し Lens にも出る。ロックも作成もしない）。
    現在の fact_core、説明の規則（fact_core_rules・explanation_rules・language_rules）、
    validation、floor（下限）、説明とフィードバック、judgment_request、
    posture、説明の後に聞く 1 問の question（引用する事実は雛形に埋め込まず
    question.quoted_fact に別に返す）を返す。
    judgeable_kinds（spec_policy / premise_dependent / technical のうち読み手が判断できる
    もの。読み手が答えるまでは省き、その間は尋ねる問いを返す）と reader_hint
    （more_detail / simpler。この呼び出しだけ）で変わるのは language_rules・
    judgment_request・question の 3 キーだけ、姿勢で変わるのは posture だけ。
    floor は external_irreversible・unknown・fact_core なしの時に判断できる人の確認を
    求め、judgment_request に優先する。応答は出口で scrub_view を掛ける。
    get と違い、ほかの ADR の lineage を走査しないので linked_from と片側だけの関係の
    警告を持たず、get の字数の予算（decision_get_truncated）も掛けない（上限は view の
    件数の上限で決まる）。"""

@mcp.tool()
def pm_add_explanation(decision_id: str, fact_core_version: int,
                       paragraphs: list[dict], question: dict | None = None,
                       project_path: str | None = None) -> dict:
    """AI が現在の fact_core から書いた説明を保存する（S2。書き込み専用で Lens には
    出さない）。paragraphs: [{"fact_ids": [1〜2 個。先頭が主 ID], "text": ...}]。
    現在の版の全事実が mermaid の図だけではない段落の主 ID にあること（D4）と、版が
    現在であること（D5）だけを確かめ、正確さは確かめない（accuracy: unconfirmed）。
    question は brief が返した問い（judgeable_kinds_question は拒否する）。
    その ADR の lineage のロックだけを取り、lifecycle・status・decisions.yaml は変えない。"""

@mcp.tool()
def pm_add_feedback(decision_id: str, feedback_kind: str, text: str,
                    explanation_id: str | None = None,
                    fact_ids: list[str] | None = None,
                    respondent_scope: str = "unknown",
                    project_path: str | None = None) -> dict:
    """ADR についてのユーザーの返事を、ユーザーの言葉のまま記録する（S2。書き込み専用で
    Lens には出さない）。feedback_kind: premise_mismatch | what_if | unacceptable |
    try_alternative | approve | reject | comment | check_answer（説明の後の問いへの答え。
    explanation_id が要る）。ID は ADR-NNN.FB-n で、pm_update_decision の caused_by から
    指せる。respondent_scope（can_judge | cannot_judge | unknown）は申告で、検証しない。
    承認・却下を記録しても lifecycle と status は変えない。点数は付けない。
    その ADR の lineage のロックだけを取り、lineage が無ければ始める。"""

@mcp.tool()
def pm_update_decision_posture(decision_posture: str, reason: str,
                               project_path: str | None = None) -> dict:
    """プロジェクトの姿勢（bold | cautious | unset）を変える（S2。書き込み専用で Lens には
    出さない）。ユーザーが求めた時だけ、ユーザーの reason（必須。redact してから保存）を
    添えて使う。.pm/decision_policy.yaml の履歴に追記し、変更のたびに info の
    decision_posture_changed を返す。"""

# ─── 分析 ───

@mcp.tool()
def pm_velocity(project_path: str | None = None, weeks: int = 4) -> dict:
    """過去N週のベロシティ（完了タスク数/週）を計算。
    トレンド（上昇/下降/横ばい）も判定。"""

@mcp.tool()
def pm_risks(project_path: str | None = None) -> list:
    """リスク・課題を一覧。期限超過タスク、長期blocked、
    フェーズ遅延を自動検知して含める。"""

# ─── ビジュアライゼーション ───

@mcp.tool()
def pm_dashboard(project_path: str | None = None, format: str = "html") -> str:
    """ダッシュボードを生成。
    project_path 指定時: 単体プロジェクトビュー
    project_path=None: 全プロジェクト横断ビュー
    format: html | text"""

# ─── ディスカバリー & 管理 ───

@mcp.tool()
def pm_discover(scan_path: str = ".") -> list:
    """指定パス配下を再帰スキャンし、
    .pm/ を持つ未登録プロジェクトを自動でレジストリに追加。
    デフォルトはカレントディレクトリ。"""

@mcp.tool()
def pm_cleanup() -> dict:
    """レジストリのヘルスチェック。
    パスが存在しないプロジェクトを検出し、除去を提案。"""

@mcp.tool()
def pm_list() -> list:
    """レジストリに登録された全プロジェクトの一覧と概要を返す。"""

# ─── メンテナンス ───

@mcp.tool()
def pm_update_rules(project_path: str | None = None,
                    target: str = "auto",
                    dry_run: bool = False) -> dict:
    """CLAUDE.md / AGENTS.md の PM Lens ルールセクションを最新テンプレートに更新（ADR-008、§6 参照）。
    target は {auto, all} + hosts.HOSTS の全 host id（現在 claude-code, codex, cursor, grok）。auto は filesystem/marker/CLAUDECODE
    で検知された host のみ対象。マーカーで識別して PM Lens セクションのみ置換。"""

@mcp.tool()
def pm_update_claudemd(project_path: str | None = None) -> dict:
    """[Legacy alias] pm_update_rules(target="claude-code") に delegate。
    v0.4.x の dict response shape を完全保持。v0.6.0 以降 DeprecationWarning を発火、
    v1.0.0 で削除予定（PMSERV-055）。"""
```

### 4.2 CLI エントリポイント

```python
# pmlens/__main__.py
import click

@click.group()
def cli():
    """PM Lens — Claude Code Project Management"""
    pass

@cli.command()
def install():
    """Claude Code にMCPサーバーを登録する。
    内部で `claude mcp add --scope user pmlens -- <path> serve` を実行。"""

@cli.command()
def uninstall():
    """Claude Code からMCPサーバー登録を解除する。
    内部で `claude mcp remove pmlens --scope user` を実行。"""

@cli.command()
def serve():
    """MCP Server を起動（Claude Code から呼ばれる）。"""
    mcp.run(transport="stdio")

@cli.command()
@click.argument("scan_path", default=".")
def discover(scan_path):
    """ローカルプロジェクトをスキャンしてレジストリに登録。"""

@cli.command()
def status():
    """CLI から直接プロジェクト状態を確認（MCP不要）。"""

@cli.command()
def migrate():
    """pm-agent からの移行。旧 MCP 登録を解除し、新 pmlens として再登録。
    1. claude mcp remove pm-agent --scope user
    2. claude mcp add --scope user pmlens -- <path> serve
    3. ~/.pm/registry.yaml の整合性チェック
    4. CLAUDE.md 内の pm-agent 言及を警告"""

@cli.command("update-rules")
@click.option("--target", "-t",
              type=click.Choice(list(TARGET_CHOICES)),  # registry-derived (PMSERV-165)
              default="auto", show_default=True,
              help="Which host's rule file to update.")
@click.option("--dry-run", is_flag=True,
              help="Show planned changes without writing.")
@click.option("--all", "all_projects", is_flag=True,
              help="Apply to every registered project.")
def update_rules_cmd(target, dry_run, all_projects):
    """CLAUDE.md / AGENTS.md の PM Lens ルールを最新版に更新（ADR-008、multi-host 対応）。"""

@cli.command("update-claudemd")
@click.option("--all", "all_projects", is_flag=True, help="Update all registered projects.")
def update_claudemd_cmd(all_projects):
    """[Legacy] update-rules --target=claude-code と等価。v0.6.0 以降 deprecated。"""

if __name__ == "__main__":
    cli()
```

### 4.3 Lens Mode / Desktop Outbox 到達可能性マトリクス (ADR-039)

> 本節は Desktop⇔Code 双方向 Outbox（`docs/issues/DESIGN_desktop-outbox-two-way.md`、
> ADR-039）の T7 で追記。§4.1 のツール一覧は Phase 1-7（v0.5.0）時点のもので、
> `PM_LENS` / `PM_DESKTOP_WRITE` ゲーティングと Outbox ツール群（後発）を
> 反映していない既知のドリフトがある。本節はその差分を埋めるための独立した
> 追記であり、§4.1 自体の書き直しはスコープ外。

`server.py` の `_tool()` デコレータは、2つの環境変数フラグで登録するツール
集合を切り替える:

- `PM_LENS=0`（デフォルト、Claude Code）— 全ツールを登録。
- `PM_LENS=1`（Lens viewer、Claude Desktop / Cowork）— `RO_ALLOWLIST` +
  `OUTBOX_READ_ALLOWLIST` のみ登録。それ以外は素の関数を返し MCP 経由で
  不可視化する。
- `PM_LENS=1` + `PM_DESKTOP_WRITE=1`（Desktop outbox host、ADR-019）— 上記に
  加えて `OUTBOX_WRITE_ALLOWLIST` も登録する。`OUTBOX_READ_ALLOWLIST`
  （`pm_outbox_pending`）は read-only なので `PM_DESKTOP_WRITE` の値に
  関わらず常に登録される（PMSERV-145）。

不変条件マトリクス（`server.py` の `RO_ALLOWLIST` / `OUTBOX_READ_ALLOWLIST` /
`OUTBOX_WRITE_ALLOWLIST` を実コードから確認して作成。設計意図の記憶ではなく
現在の実装値）:

| ツール | Code | Lens viewer (`PM_LENS=1`) | Desktop outbox host (`PM_LENS=1` + `PM_DESKTOP_WRITE=1`) |
|---|---|---|---|
| `pm_recall` / `pm_status` 等の read | ✅ | ✅ (本体 `.pm/memory.db` は read-only のまま) | ✅ |
| `pm_decision_query`（ADR と lineage の読み取り。書き込みなし） | ✅ | ✅ | ✅ |
| `pm_decision_brief`（1 件の ADR の説明に要るもの。decisions.yaml・その ADR の lineage・decision_policy.yaml を書かずに読む。ほかの ADR の lineage は走査しない。S2） | ✅ | ✅ | ✅ |
| `pm_add_decision` / `pm_update_decision` / `pm_add_explanation` / `pm_add_feedback` / `pm_update_decision_posture`（ADR・lineage・姿勢の書き込み） | ✅ | ❌ | ❌ |
| `pm_outbox_pending` | ✅ | ✅ | ✅ |
| `pm_outbox_remember` / `pm_outbox_log` | ✅ | ❌ | ✅ |
| `pm_outbox_merge` / `pm_outbox_reject` | ✅ | ❌ | ❌ |
| `pm_add_task` 等の mutator | ✅ | ❌ | ❌ |

**R5: Desktop からの merge は非対応（意図的な非スコープ）。**
`pm_outbox_merge` / `pm_outbox_reject` はどの `PM_LENS` の組み合わせでも
`RO_ALLOWLIST` / `OUTBOX_READ_ALLOWLIST` / `OUTBOX_WRITE_ALLOWLIST` の
いずれにも含まれないため、Desktop outbox host（write 権限あり）からでも
到達不可能である。これはガードの取りこぼしではなく設計判断そのもの:
merge はプロジェクト本体の `.pm/memory.db` へ実際に書き込む工程であり、
その一手を Claude Code 側だけに残すことで、2つのホストが同一エントリを
二重にマージしてしまう事故を構造的に排除している。保留中のエントリは
`pm_outbox_pending` でどちらのホストからでも確認できるので、内容を確認した
うえで Claude Code 側から merge / reject する運用とする。この一手間を
解消する将来のクラウド同期機能が計画されており、それまでの案内として
`pm_outbox_pending` のレスポンス（`_OUTBOX_PENDING_NOTE_LENS`）に同旨の
文言を埋め込んでいる。

**スコープ: per-HOME であり、マシン跨ぎではない。**
`~/.pm/desktop/desktop.db` はプロセスの `$HOME` 配下に置かれる
（`default_outbox_db_path()`）。したがって Desktop⇔Code の橋渡しは
**同一マシン上の同一 HOME** に限られる。同一マシン内の Desktop→Code /
Desktop→Desktop（複数セッション）の引き継ぎは解決するが、2台の異なる
マシン間での Outbox エントリ共有は行わない。マシン跨ぎの同期は将来の
クラウド同期 MVP のスコープであり、本設計（ADR-039）の対象外。

**使用例（`pm_recall(include_outbox=true)` と未登録プロジェクトのフロー）。**

```
# 未マージの Desktop エントリを recall コンテキストに重ね合わせる
pm_recall(project_path=".", include_outbox=true)
# -> 通常の pm_recall レスポンスに outbox_entries[] +
#    outbox_summary{pending_total, project_pending, unscoped_pending, scope}
#    が追加される（AD-5: scope="project" のとき、source_project を resolve()
#    して project_path と比較する。pm_outbox_pending の filter_project は
#    非 resolve の完全一致なので挙動が異なる — §4.1 ではなく PMSERV-146 参照）

# Claude Code でまだ pm_init していないプロジェクト宛てに Desktop から
# 保存しても、保存自体は失敗しない（エラーではなく案内として扱う。PMSERV-147）
pm_outbox_remember(content="...", source_project="/path/to/new-project")
# -> status: "saved" に加えて warnings[] エントリが付与される:
#    {"code": "unregistered_project",
#     "remediation": "Claude Code が使える場合はそのパスで pm_init し、
#     その後 pm_outbox_merge を実行 ..."}
```

---

## 5. installer.py 設計

### 5.1 `claude mcp add` 方式（v0.4.x までの主 API、現在は legacy alias）

> **v0.5.0 以降の primary API は §5.2 のマルチホスト戦略**。本節は
> 後方互換 `install_mcp() / uninstall_mcp()` の歴史的記録。
> これらは PMSERV-055 により **v0.6.0 以降 `DeprecationWarning` を発火、v1.0.0 で削除** 予定。
> 内部的には `install_claude_code() / uninstall_claude_code()` (§5.2.3) に
> delegate するシンプルな wrapper として残置されている。

設計書 v0.2.0 では `~/.claude/settings.json` を直接編集する方式だったが、
実運用で Claude Code が MCP 設定を `~/.claude.json` で管理していることが判明。
公式の `claude mcp add` コマンド経由に修正済み。

```python
"""Claude Code MCP 設定の自動インストーラー。"""

import shutil
import subprocess
from pathlib import Path

def install_mcp():
    """PM Lens を Claude Code の MCP サーバーとして登録。
    claude mcp add --scope user コマンドを使用。"""
    pm_server_path = shutil.which("pmlens")
    if pm_server_path is None:
        raise RuntimeError("pmlens command not found in PATH")
    
    try:
        subprocess.run(
            ["claude", "mcp", "add", "--scope", "user",
             "pmlens", "--", pm_server_path, "serve"],
            check=True, capture_output=True, text=True
        )
        print("✓ PM Lens registered in Claude Code (user scope)")
        print("  Restart Claude Code to activate")
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"Failed to register MCP server: {e.stderr}")
    except FileNotFoundError:
        raise RuntimeError("'claude' command not found. Is Claude Code installed?")

def uninstall_mcp():
    """PM Lens の MCP 登録を解除。"""
    try:
        subprocess.run(
            ["claude", "mcp", "remove", "pmlens", "--scope", "user"],
            check=True, capture_output=True, text=True
        )
        print("✓ PM Lens unregistered from Claude Code")
    except subprocess.CalledProcessError:
        print("PM Lens was not registered")
    except FileNotFoundError:
        print("'claude' command not found")

def migrate_from_pm_agent():
    """pm-agent から PM Lens への移行。
    1. 旧 pm-agent の MCP 登録を解除
    2. 新 pmlens を MCP サーバーとして登録
    3. registry.yaml の整合性チェック
    4. 各プロジェクトの CLAUDE.md に pm-agent 言及があれば警告
    """
    # 1. 旧登録解除
    try:
        subprocess.run(
            ["claude", "mcp", "remove", "pm-agent", "--scope", "user"],
            check=True, capture_output=True, text=True
        )
        print("✓ Old pm-agent MCP registration removed")
    except subprocess.CalledProcessError:
        print("  pm-agent was not registered (skipping)")
    
    # 2. 新登録
    install_mcp()
    
    # 3. registry チェック
    registry_path = Path.home() / ".pm" / "registry.yaml"
    if registry_path.exists():
        print(f"✓ Registry at {registry_path} is intact")
    else:
        print("⚠ Registry not found at ~/.pm/registry.yaml")
    
    # 4. CLAUDE.md 警告
    if registry_path.exists():
        import yaml
        registry = yaml.safe_load(registry_path.read_text()) or {}
        projects = registry.get("projects", [])
        for proj in projects:
            claude_md = Path(proj["path"]) / "CLAUDE.md"
            if claude_md.exists():
                content = claude_md.read_text()
                if "pm-agent" in content or "pm_agent" in content:
                    print(f"⚠ {claude_md} contains 'pm-agent' references — please update manually")
    
    print("\n✓ Migration complete. Restart Claude Code to activate.")
```

### 5.2 Multi-Host インストーラー戦略 (ADR-007)

#### 5.2.1 背景

2026-04-27 の運用検証で、ユーザーが Codex CLI から PM Lens を呼び出そうとした際、
`~/.codex/config.toml` に登録が無く起動できないことが判明 (実例: iterm-color プロジェクト、
手動追記で復旧済)。Claude Code (`~/.claude/`) と Codex CLI (`~/.codex/`) は
MCP 設定ストアが完全に分離しており、片方への登録はもう片方に伝播しない。

ADR-007 では、(A) ドキュメント追記のみ / (B) 別バイナリ pm-server-codex 切り出し /
(C) 既存 installer に target 引数追加 / (D) シェルスクリプトでの同時セットアップ
を比較検討した結果、**案 (C)** を採用。

#### 5.2.2 設計原則 (ADR-007 + ADR-008 共通)

1. **detect-then-patch**: 設定ファイルの存在を検知してから処理。Codex 未インストール環境では skip (副作用ゼロ)
2. **冪等性**: 既存セクションがあれば skip または command のみ更新。重複セクション化を防ぐ
3. **タイムスタンプ付きバックアップ**: 編集前に `~/.codex/config.toml.bak.<YYYYMMDD-HHMMSS>` を生成
4. **dry-run モード**: `--dry-run` で書き込まないプレビュー。実際の差分を表示
5. **絶対パス埋め込み**: `Path(sys.executable).parent / "pmlens"` を resolve した値を書き込む。Codex のサンドボックス (PATH を絞る) でも確実に起動できる
6. **対称的アンインストーラ**: `install` と同じ `target` 解決ロジックで逆操作

#### 5.2.3 関数構成 (現行 primary API)

```python
"""Multi-host MCP installer (Claude Code + Codex CLI)."""

# Claude Code 側 — claude mcp add subprocess 経由
def install_claude_code(*, dry_run: bool = False) -> InstallResult: ...
def uninstall_claude_code(*, dry_run: bool = False) -> InstallResult: ...

# Codex 側 — ~/.codex/config.toml を tomlkit で部分編集
def install_codex(*, dry_run: bool = False) -> InstallResult: ...
def uninstall_codex(*, dry_run: bool = False) -> InstallResult: ...

# オーケストレータ (target 解決 + 各 host 呼び出し + 失敗の構造化)
def install(target: str = "claude-code", *, dry_run: bool = False) -> InstallSummary: ...
def uninstall(target: str = "claude-code", *, dry_run: bool = False) -> InstallSummary: ...
```

`install` / `uninstall` の **デフォルトは `target="claude-code"`** であり、`auto` ではない。
これは v0.4.x からの後方互換のための保守的選択 — 既存ユーザーが `pmlens install` を打ったとき、
知らずに Codex 設定が編集されるのを防ぐ。multi-host 化したい場合は明示的に
`--target auto` / `--target all` / `--target codex` を渡す opt-in モデル。

#### 5.2.4 target 値の意味論

| target          | 検知ロジック                                    | 効果                                                    |
| --------------- | ---------------------------------------------- | ------------------------------------------------------ |
| `claude-code`   | 単一 host (CLI default for install/uninstall)   | 他 host の設定を一切 open しない                        |
| `codex`         | 単一 host                                       | 他 host の設定を一切 open しない                        |
| `cursor`        | 単一 host                                       | `~/.cursor` がある場合に限り `mcp.json` を作成          |
| `grok`          | 単一 host                                       | 他 host の設定を一切 open しない                        |
| `auto`          | 各 host の install marker で判定 (`~/.codex/config.toml` / `~/.cursor` / `~/.grok/config.toml`) | 検知された host のみ register |
| `all`           | 既知 host 全てを試行                            | **未インストール host の config は作成せず `skipped`**   |

> PMSERV-165 以前この表は「`all` は Codex config 不在でも作成」と書いていたが、
> 実装は一度もそうではなかった（`_install_toml_host` は config 不在なら
> `status="skipped"` を返す）。ホスト一覧は `pmlens.hosts.HOSTS` が SSoT。

関連コマンド `pmlens update-rules` (ADR-008、§5.3 参照) は **デフォルト `target=auto`** であり、
新規 API として最初から multi-host 検知を採用している。この非対称性は API design の
「新 API は理想的に、既存 API は保守的に」原則の実例。

#### 5.2.5 tomlkit を採用した理由

Codex CLI の `~/.codex/config.toml` にはユーザー手書き設定 (model 選択、tool 設定、
profile 等) が含まれる可能性が高く、編集時にコメント・順序・空行を保持することが必須要件。

| ライブラリ           | 機能                | コメント保持 | 備考                                  |
| -------------------- | ------------------- | ------------ | ------------------------------------- |
| `tomllib` (標準)     | read-only           | —            | Python 3.11+ 同梱、書き込み不可       |
| `tomli_w`            | write-only          | × (破壊)     | コメント・順序を再生成、整形が変わる  |
| **`tomlkit`** (採用) | round-trip 部分編集 | ✓ (保持)     | ~150KB pure python、新規依存に追加    |

#### 5.2.6 InstallResult / InstallSummary

```python
from dataclasses import dataclass, field

@dataclass(frozen=True)
class InstallResult:
    """Outcome of (un)registering PM Lens in a single host."""

    target: str                        # "claude-code" or "codex"
    status: str                        # "installed" | "uninstalled" | "already_registered" | "skipped" | "failed"
    message: str                       # Human-readable detail (back-compat substrings preserved)
    backup_path: str | None = None     # Set only when host edits a file (Codex), None for CLI-driven hosts
    is_dry_run: bool = False           # True → status describes what *would* have happened


@dataclass(frozen=True)
class InstallSummary:
    """Aggregated results across hosts processed by install / uninstall."""

    results: list[InstallResult] = field(default_factory=list)

    @property
    def overall_status(self) -> str:
        """Priority: failed > installed > uninstalled > already_registered > skipped."""
        ...

    @property
    def message(self) -> str:
        """One ``[target] message`` line per result, joined by newlines."""
        ...
```

`overall_status` を property にしているのは **per-host 結果から派生する値** のため。
固定フィールドだと per-host 状態と矛盾するリスクがあり、状態の単一ソースを `results` に集約する設計。

#### 5.2.7 UI presentation の単一ソース

CLI 側 (`pmlens install`) は `_print_install_summary(summary)` ヘルパで出力を構築する。
このヘルパが **`[dry-run]` タグ表示と prefix (`✓` / `✗`) 判定の単一ソース** であり、
`InstallResult.message` には含めない。これにより:

- Python API 利用者は構造化された `InstallResult` を直接処理できる
- CLI 利用者は人間可読な 1 行/host のフォーマットを受け取る
- 将来 dashboard / HTML 出力を追加しても data layer に変更不要

```python
# __main__.py:_print_install_summary
prefix = "✗" if r.status == "failed" else "✓"
dry_tag = "[dry-run] " if r.is_dry_run else ""
click.echo(f"{prefix} {dry_tag}{r.target}: {r.message}")
```

`failed` 以外 (`installed`, `uninstalled`, `already_registered`, `skipped`) はすべて
**成功扱い** (`✓`)。これは「PM Lens がやるべきことをやった or やる必要がなかった」を
肯定的に表示する設計判断。

#### 5.2.8 後方互換と廃止スケジュール

`install_mcp() / uninstall_mcp()` (§5.1) は v0.4.x 互換 alias として残置:

| Version  | Action                                                      |
| -------- | ----------------------------------------------------------- |
| v0.5.0   | alias 残置、新 API (`install` / `uninstall`) が primary    |
| v0.6.0   | `DeprecationWarning` 発火開始 (PMSERV-055)                  |
| v1.0.0   | alias 削除                                                  |

**ADR-007 amendment 候補**: CLAUDE.md backup を AGENTS.md と対称化 (PMSERV-058、当初 v0.6.0 を目標としたが現時点で deferred)。
v0.5.0 では Claude Code 側は `claude mcp add` 経由のため backup_path=None、
Codex 側のみ backup を作成する非対称が一時的に発生する。

#### 5.2.9 既知の制約

- **絶対パス埋め込み**: pyenv 等で Python 環境を切り替えると `which pmlens` の
  resolve 先が変わるため、再 install が必要
- **2 ファイル同期**: `~/.claude/settings.json` と `~/.codex/config.toml` の片方だけ
  ユーザーが手動編集した場合の差分検知ロジックは未実装 (将来課題)
- **`pmlens migrate` の Codex 側**: pm-agent → pmlens 移行ヘルパは Claude Code
  側のみ対象 (旧 pm-agent は Codex CLI に登録されることがそもそも無かったため scope 外)
- **`force_recreate` 等の高度なフラグは v0.5.0 では公開せず**、冪等性で十分なケースを
  優先。必要に応じて follow-up タスクで段階的に公開

---

## 6. rules.py 設計 (ADR-008)

### 6.1 背景と動機

2026-04-27 の運用検証で iterm-color プロジェクトを Codex CLI から `pm_init`
した際、`.pm/` と `CLAUDE.md` は作成されたが `AGENTS.md` (Codex の
プロジェクト指示ファイル) は一切更新されないことが判明。当時の
`pmlens/claudemd.py` は 236 行すべて "CLAUDE.md" にハードコードされており、
AGENTS.md の認知がコードベース内にゼロだった。

Codex は `AGENTS.md` を読んでプロジェクト指示を取得するため、Codex 利用者には
PM Lens の運用ルール (`pm_status` 自動実行・タスク状態管理・ADR 提案 等の
行動規範) が一切伝わらない状態。先行事例として SynapticLedger は
`install.sh` で CLAUDE.md と AGENTS.md の両方を更新する設計を採用しており、
PM Lens も同様の対称性を確保する必要があった。

### 6.2 モジュール構造の進化 (claudemd.py → rules.py)

| Version | Status                                                                       |
| ------- | ---------------------------------------------------------------------------- |
| v0.4.x  | `claudemd.py` が CLAUDE.md 専用                                              |
| v0.5.0  | `rules.py` に rename + 多ターゲット汎用化、`claudemd.py` は re-export shim   |
| v0.6.0  | `claudemd.py` shim に `DeprecationWarning` (PMSERV-055)                      |
| v1.0.0  | `claudemd.py` shim 削除                                                       |

shim は次のような 1 行モジュールとして残置:

```python
# src/pmlens/claudemd.py (v0.5.0 backward-compat shim)
from .rules import (  # noqa: F401
    TEMPLATE_VERSION,
    ensure_claudemd,
    update_claudemd,
    get_claudemd_status,
)
```

`tests/test_claudemd.py::TestShimIdentity` が `claudemd.X is rules.X` を
assert することで、import path の透過性を構造的に保証している
(PMSERV-044 cross-check R7)。

### 6.3 inject_pm_rules 統合 API

```python
def inject_pm_rules(
    project_root: Path,
    *,
    target: str = "auto",
    dry_run: bool = False,
) -> InjectSummary: ...
```

`target` の許容値は **{"auto", "all"} + `hosts.HOSTS` の全 host id**（PMSERV-165 以降は registry 由来。現在 claude-code / codex / cursor / grok）
(ADR-008 amendment A1/A2、`utils.TARGET_CHOICES`)。`auto` がデフォルトであり、
`installer.py` の `install` (default `claude-code`) と非対称になっている。
理由: `inject_pm_rules` / `pm_update_rules` は v0.5.0 で **新規追加** の API
なので v0.4.x ベースラインが存在せず、最初から multi-host 対応をデフォルト化
できる。一方 `install` は v0.4.x からの後方互換のため `claude-code` を保つ
("新 API は理想的に、既存 API は保守的に" 原則)。

### 6.4 host 検知ロジック (ADR-008 amendment A3)

`target="auto"` 時の `detect_hosts(project_root) -> tuple[list[str], str]` は
4 段階の signal を集約する:

1. **filesystem (primary)**: `shutil.which("claude")` の存在 → `claude-code`、
   `~/.codex/config.toml` の存在 → `codex`
2. **marker (positive signal)**: 既存 `CLAUDE.md` / `AGENTS.md` 内の
   `<!-- pm-server:begin -->` マーカー → 該当 host
3. **`CLAUDECODE` env (positive only)**: 環境変数 `CLAUDECODE=1` → `claude-code`
4. **tertiary fallback**: 何も検知されなかった場合 `["claude-code"]` を返す
   + `detection_source="fallback"` で UX 警告を促す

Codex CLI の env は **使わない**: Codex は `[shell_environment_policy]` で
env を strip する設計のため env 検知は不可能 (Domain Expert findings、
KR-002)。MCP `clientInfo` 経由検知も却下: FastMCP が public API として
expose していないため依存が unsafe。

戻り値の `detection_source` は以下のいずれか:

| 値                          | 意味                                              |
| --------------------------- | ------------------------------------------------- |
| `filesystem+marker+env`     | 上記 1-3 のいずれか以上で detect された           |
| `fallback`                  | 何も signal が無く `["claude-code"]` を返した     |
| `explicit`                  | `target != "auto"` で呼ばれ、検知をスキップした   |

CLI 側 (`pmlens update-rules`) は `detection_source == "fallback"` を検出すると
警告メッセージ "⚠ No host detected... pass --target=codex" を per-host 出力の
**前** に表示する (`__main__._print_inject_summary`)。

### 6.5 InjectResult / InjectSummary

```python
from dataclasses import dataclass, field
from pathlib import Path

@dataclass(frozen=True)
class InjectResult:
    """Outcome of injecting PM Lens rules into a single rule file."""

    target_file: str                 # "CLAUDE.md" or "AGENTS.md"
    host: str                        # "claude-code" or "codex"
    status: str                      # "created" | "appended" | "updated" | "skipped" | "failed"
    message: str                     # Human-readable detail (no [dry-run] / backup path)
    backup_path: Path | None = None  # Set only for AGENTS.md edits in v0.5.0
    is_dry_run: bool = False


@dataclass(frozen=True)
class InjectSummary:
    """Aggregate outcome of an inject_pm_rules invocation."""

    results: list[InjectResult] = field(default_factory=list)
    detected_hosts: list[str] = field(default_factory=list)
    detection_source: str = "explicit"          # see §6.4
    created: list[str] = field(default_factory=list)   # newly created target files
    updated: list[str] = field(default_factory=list)   # existing files whose marker was rewritten
    overall_status: str = "skipped"             # priority: failed > skipped > updated > created
```

`message` フィールドには **`[dry-run]` タグや backup_path を含めない**
設計判断 (PMSERV-044 cross-check R6) — それらは `__main__._print_inject_summary`
が UI 層で唯一付加する。これにより Python API 利用者と CLI 利用者が同じ
data class を矛盾なく消費できる (PMSERV-039 L1 lesson の継承、§5.2.7 と同じ
パターン)。

### 6.6 マーカー規約とテンプレート version

CLAUDE.md / AGENTS.md ともに同一形式のマーカーで PM Lens セクションを区切る:

```markdown
<!-- pm-server:begin v=15 -->
## PM Lens 自動行動ルール（v15）
... (テンプレート本文) ...
<!-- pm-server:end -->
```

- `v=N`: テンプレート version (v0.5.0 では `7`、ADR-054 で `15`)。v15 から見出しにも
  版を出す（Claude Code は HTML コメントのマーカーをモデルに渡さないため）
- 版は後戻りしない (ADR-055): 既存の節が TEMPLATE_VERSION より新しい時、
  `pm_update_rules` / `update_claudemd` は書き換えずに skipped と
  `rules_newer_than_server` を返す（`force` で意図的に戻せる）
- `_replace_pm_section(path, content, template)` がマーカー区間のみを
  in-place 置換し、ユーザー手書き内容を完全保持
- `pm_init` 時はマーカー区間が無ければ末尾に追記 (`status="appended"`)、
  あれば既存内容として尊重 (`status="skipped"`)
- `pm_update_rules` (always-replace) と `pm_init` (skip-if-up-to-date) で
  異なるセマンティクスを持つため、関数を分けている

### 6.7 atomic write 共通化 (Amendment A6 / PMSERV-048 / ADR-011)

`rules.py` と `installer.py` の両方が `utils._atomic_write_text(path, content)`
を使用する。実装は `tempfile.mkstemp(dir=path.parent, suffix=".tmp")` ベース
で、固定 `.tmp` suffix の race 衝突 (cross-check R8 で発見した installer の
latent bug) を排除する。

PMSERV-048 (ADR-011) で `storage.py` の全 yaml 書き込みも `_atomic_write_text`
経由に統一した。さらに `storage._yaml_transaction(base_dir, filename, timeout=5)`
context manager を追加し、12 mutator (`add_*` / `update_*` 系) の read-modify-write
全体を `filelock` ベースの per-file lock で囲むことで、複数プロセス間の
**lost update** を構造的に排除した。lock ファイルは `.pm/.locks/{stem}.lock`
(global registry は `~/.pm/.locks/registry.lock`) に置かれ、`.pm/.locks/.gitignore`
を自動生成して commit 漏れを防ぐ。`workflow.advance_step` / `pm_init` の
project 初期保存 / `pm_cleanup` の registry mutation など mutator を介さない
直接書き込みも同じ transaction で wrap している。

Decision Lineage（ADR-056 S1）の lineage のロックは、ADR ごとに
`.pm/.locks/decision_lineage-ADR-NNN.lock` へ平らに置く（daily の
`daily-YYYY-MM-DD.lock` と同じ形。`decision_lineage/` にはデータファイルしか置かない）。
2 つの台帳のロックを入れ子にするのはここが初めてなので、順序を
decisions → decision_lineage-ADR-NNN の 1 通りに限り、`_yaml_transaction` が
スレッドごとの保持中ロックのスタックで実行時に検査する。lineage のロックを持ったまま
decisions のロックを取る呼び出しと、lineage のロックを 2 つ同時に取る呼び出しは、
待たずに `PmServerError`（lock order violation）になる。順位を持たない label
（tasks / knowledge / registry / daily-… など）は検査しない。S2 の書き手は lineage の
ロックだけを取り、その中で decisions のロックを取らない。ロックファイルは削除しないので、
ADR 1 件につき 1 個残る（daily と同じ扱い）。

```python
def _atomic_write_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(content)
        os.replace(tmp_name, path)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise
```

加えて、PMSERV-044 の実環境 smoke で発見された **umask permission bug** も
ここで解消されている: `mkstemp` のデフォルト 0600 mode が destination に
そのまま leak しないよう、書き込み後に umask を尊重した mode (`0o644 & ~umask`)
へ正規化する。

### 6.8 後方互換: claudemd.py shim と pm_update_claudemd alias

`pm_update_claudemd` MCP ツールは v0.5.0 で **legacy alias** として残置され、
内部的には `pm_update_rules(target="claude-code")` に delegate する。ただし
**戻り値の dict shape は v0.4.x のまま完全保持**:

```python
{
    "status": "updated",
    "message": "...",
    "template_version": 7,
    "before": {...},
    "after": {...},
}
```

`pm_update_rules` は新形式の per-host dict を返すが、`pm_update_claudemd` の
v0.4.x 利用者は新形式を観測しないため後方互換が確保される
(PMSERV-044 cross-check R3、`tests/test_server.py::test_pm_update_claudemd_returns_legacy_dict_shape`
で構造的に保証)。

### 6.9 既知の制約

- **AGENTS.md backup 非対称**: v0.5.0 では AGENTS.md のみ timestamped backup
  を作成、CLAUDE.md は v0.4.x 互換のため backup 非作成。PMSERV-058 として
  対称化予定 (当初 v0.6.0 を目標としたが現時点で deferred)
- **マーカー規約に従わない外部ツール**: 古い手書き `CLAUDE.md` (マーカー無し)
  はマーカー検知 (§6.4 の signal 2) に拾われない。filesystem 検知 (signal 1)
  でカバーされる前提
- **並行プロセスからの lost update**: PMSERV-048 (ADR-011) で `.pm/` 配下の
  全 yaml に対して filelock ベースの per-file 排他ロックを実装済。同一プロジェクトを
  Claude Code + Codex CLI など複数セッションが同時操作しても lost update は発生しない。
  `_atomic_write_text` 経由化で partial write 破損も構造的に排除。残課題: `pm_add_issue`
  (defect) の `add_task` + `update_task` 跨ぎ TOCTOU は PMSERV-065 で解消予定、
  `save_*` 関数群の private 化は PMSERV-067、`pm_discover` のバッチ register 最適化は
  PMSERV-066 で別途対応
- **SQLite memory.db の並行 reader/writer**: PMSERV-047 で `journal_mode=WAL` を
  採用済。writer が DB 全体ロックで他 reader を blocking する rollback journal の制約から、
  WAL の snapshot isolation に切り替えて reader/writer 並列化。`synchronous=NORMAL` で
  WAL の torn-write 回避保証下で fsync コスト削減、`busy_timeout=5000ms` で PMSERV-048
  filelock の 5s タイムアウトと統一。`_apply_pragmas()` を `MemoryStore.__init__` /
  `sync_to_global` / `search_global` の 3 接続箇所で呼ぶ。WAL モードは `.db` ヘッダに
  persistent なので既存ファイルは初回接続時に自動マイグレート、データ移行不要
- **テンプレート version の bump**: `TEMPLATE_VERSION` を上げると、既存ユーザーの
  CLAUDE.md / AGENTS.md について次回 `pm_status` が `rules_outdated` を警告し、
  ユーザーの同意の上で `pm_update_rules(target='existing')` が更新する (ADR-055)。
  v0.5.0 では v7 据え置きのため、v0.4.x からアップグレードしてもユーザーの
  指示ファイルは破壊されない

---

## 7. discovery.py 設計

```python
"""プロジェクトの自動検出と情報推定。"""

from pathlib import Path
import tomllib, json, subprocess

def detect_project_info(project_path: Path) -> dict:
    """プロジェクトディレクトリからメタ情報を自動推定。
    package.json, pyproject.toml, Cargo.toml, .git, README.md を読む。"""
    info = {
        "name": project_path.name,
        "display_name": project_path.name,
        "version": "0.1.0",
        "repository": None,
        "description": "",
    }
    
    # package.json (Node.js)
    pkg_json = project_path / "package.json"
    if pkg_json.exists():
        pkg = json.loads(pkg_json.read_text())
        info["name"] = pkg.get("name", info["name"])
        info["version"] = pkg.get("version", info["version"])
        info["description"] = pkg.get("description", "")
    
    # pyproject.toml (Python)
    pyproject = project_path / "pyproject.toml"
    if pyproject.exists():
        with open(pyproject, "rb") as f:
            pyp = tomllib.load(f)
        proj = pyp.get("project", {})
        info["name"] = proj.get("name", info["name"])
        info["version"] = proj.get("version", info["version"])
        info["description"] = proj.get("description", "")
    
    # Cargo.toml (Rust)
    cargo_toml = project_path / "Cargo.toml"
    if cargo_toml.exists():
        with open(cargo_toml, "rb") as f:
            cargo = tomllib.load(f)
        pkg = cargo.get("package", cargo.get("workspace", {}).get("package", {}))
        info["name"] = pkg.get("name", info["name"])
        info["version"] = pkg.get("version", info["version"])
        info["description"] = pkg.get("description", "")
    
    # Git remote URL
    try:
        result = subprocess.run(
            ["git", "-C", str(project_path), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            info["repository"] = result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass
    
    # README.md
    readme = project_path / "README.md"
    if readme.exists() and not info["description"]:
        lines = readme.read_text().splitlines()
        for line in lines:
            stripped = line.strip().lstrip("# ").strip()
            if stripped and not stripped.startswith("!") and len(stripped) > 10:
                info["description"] = stripped[:200]
                break
    
    return info


def discover_projects(scan_path: Path) -> list[dict]:
    """指定パス配下を再帰スキャンし、.pm/ を持つプロジェクトを発見。
    デフォルトはカレントディレクトリ（v0.2.0 ではホームディレクトリだったが修正）。"""
    found = []
    scan_path = scan_path.expanduser().resolve()
    for pm_dir in scan_path.rglob(".pm"):
        if pm_dir.is_dir() and (pm_dir / "project.yaml").exists():
            project_path = pm_dir.parent
            found.append({"path": str(project_path), "name": project_path.name})
    return found
```

---

## 8. ダッシュボード仕様

### 8.1 HTML ダッシュボード

Chart.js CDN + ダークテーマ（Jinja2 テンプレート）。

**単体プロジェクトビュー:**
- プロジェクトヘッダー（名前、ステータス、全体進捗バー）
- フェーズ進捗テーブル（各フェーズの完了率）
- カンバンボード（todo / in_progress / review / done のカード）
- ベロシティチャート（棒グラフ、週次）
- ブロッカー・リスクセクション（赤ハイライト）
- 直近アクティビティ（日次ログの最新5件）
- ADR 一覧

**全プロジェクト横断ビュー:**
- プロジェクト一覧テーブル（名前、ステータス、進捗率、健康度アイコン）
- グローバル集計（アクティブタスク数、ブロッカー数、今週完了数）
- Attention Required セクション（期限超過、長期ブロック）
- プロジェクト別ミニチャート

### 8.2 テキストフォールバック

`format="text"` 指定時は ASCII アートで簡易表示。

---

## 9. パッケージ構成

```
pmlens/                            # ← pm-agent から改名
├── pyproject.toml
├── README.md                      # 英語版
├── README.ja.md                   # 日本語版
├── LICENSE (MIT)
├── CHANGELOG.md
├── CLAUDE.md
├── .github/
│   └── workflows/
│       ├── test.yml
│       └── publish.yml
├── src/
│   └── pmlens/                    # ← pm_agent から改名
│       ├── __init__.py
│       ├── __main__.py            # CLI (click)
│       ├── server.py              # FastMCP Server (50ツール + 互換名2個)
│       ├── models.py              # Pydantic v2 (18モデル, 26 Enum)
│       ├── storage.py             # YAML CRUD
│       ├── installer.py           # claude mcp add ラッパー + migrate
│       ├── discovery.py           # プロジェクト情報自動推定
│       ├── dashboard.py           # HTML/テキスト ダッシュボード
│       ├── velocity.py            # ベロシティ・リスク検知
│       ├── utils.py               # パス解決・ID生成・集計
│       └── templates/
│           ├── dashboard_single.html
│           └── dashboard_portfolio.html
├── skill/
│   └── SKILL.md
├── tests/
│   ├── conftest.py                # registry 隔離フィクスチャ
│   ├── test_models.py
│   ├── test_storage.py
│   ├── test_server.py
│   ├── test_installer.py          # subprocess mock
│   ├── test_discovery.py
│   ├── test_dashboard.py
│   └── test_velocity.py
└── docs/
    ├── design.md                  # この設計書
    ├── status.md
    └── handoff.md
```

### 9.1 pyproject.toml

```toml
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "pmlens"
version = "0.2.0"
description = "Project management MCP Server for Claude Code — track tasks, visualize progress, manage decisions"
readme = "README.md"
license = "MIT"
requires-python = ">=3.11"
authors = [
    { name = "Shinichi Nakazato", email = "..." }
]
keywords = ["claude-code", "project-management", "mcp", "mcp-server"]
classifiers = [
    "Development Status :: 3 - Alpha",
    "License :: OSI Approved :: MIT License",
    "Programming Language :: Python :: 3.11",
    "Programming Language :: Python :: 3.12",
    "Programming Language :: Python :: 3.13",
]
dependencies = [
    "fastmcp>=2.0",
    "pydantic>=2.0",
    "pyyaml>=6.0",
    "click>=8.0",
    "jinja2>=3.0",
]

[project.scripts]
pmlens = "pmlens.__main__:cli"

[project.urls]
Homepage = "https://github.com/flc-design/pmlens"
Repository = "https://github.com/flc-design/pmlens"
Issues = "https://github.com/flc-design/pmlens/issues"
```

---

## 10. 実装計画と現在の状態

### Phase 1〜4: 完了済み ✅

Memory Layer 基盤、セッション継続、横断検索・自動化、運用ツール。
全23 MCP ツール、260+テスト。PyPI v0.3.3 公開済み。

### Phase 5: Workflow Engine ✅

テンプレートベースのワークフローエンジン。状態マシンでステップ進行を管理。

- ワークフローテンプレート（Discovery / Development）
- ループ構造（brainstorm loop_group）
- ユーザーゲート（gate: user_approval）
- ワークフロー連鎖（chain_to: development）
- 10タスク全完了

### Phase 6: Knowledge Records ✅

カジュアルな Memory と フォーマルな ADR の間を埋める構造化知識レイヤー。

- 9カテゴリ（research, market, spike, requirement, constraint, tradeoff, risk_analysis, spec, api_design）
- ワークフローステップとの produces/consumes 連携
- pm_record / pm_knowledge ツール
- 6タスク全完了

### Phase 7: Super Research & Skill エコシステム ✅

- Super Research スキル定義（skill/super-research/SKILL.md）
  - 3並列エージェント（Domain Expert, Critical Analyst, Lateral Thinker）
  - Depth Check（6次元品質評価）
  - Fact Check + Cross-Check
  - 3モード（quick / standard / full）
- super-research ワークフローテンプレート
- ダッシュボード拡張（ワークフロー進捗 + 知識マップ）
- ドキュメント更新（本文書 v0.5.0）
- 4タスク全完了

### 現在の規模

- **50 MCP ツール + 互換名2個** (server.py。full は 52 登録名・50 操作、Lens は 18 登録名、Desktop outbox 書き込みありで 20)
- **18 Pydantic モデル + 26 Enum** (models.py)
- **4,100+ テスト** (pytest)
- **5 ワークフローテンプレート** (discovery / development / super-research / brainstorming / content-pipeline)
- **2 スキル定義** (PM Lens / super-research)

---

## 11. 設計原則

1. **Zero Configuration** — `pip install` + `pmlens install` で完了
2. **Auto-everything** — 登録・検出・推定は全自動
3. **Git-friendly** — plain text YAML、git diff で追跡可能
4. **Human-readable** — YAML を手動編集しても壊れない
5. **AI-native** — Claude Code が自然に読み書きできるフォーマット
6. **Visual-first** — 数字よりグラフ、テキストよりカンバン
7. **Incremental** — 最小限から始めて段階的に機能追加
8. **Non-invasive** — プロジェクトの構造を変更しない（.pm/ を追加するだけ）
