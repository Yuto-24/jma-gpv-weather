# NavMate同梱wheelの再現

- ID: vendor-wheel
- Status: verified
- Scope: NavMateの同梱wheelを同じコミットから再ビルドするとき
- Last verified: 2026-12-28
- Evidence: [NavMateの依存記録](https://github.com/Yuto-24/NavMate/blob/326a7f1909f9cbf2437fb958928083ff7d35648b/vendor/README.md)、[MSLP追加](https://github.com/Yuto-24/jma-gpv-weather/pull/29)

## 版と原本

タグ `v0.2.1` は改名前の `jma-msm-wind` を指す。NavMateが採用した
`jma-gpv-weather` 0.8.0 の原本は `dcfc7aa`。#29 の `7729ee1` も
0.8.0 を名乗るが、後者だけが `MslpQuery` を含む。採用したwheelの版、
ビルド元コミット、SHA-256を一緒に確認する。

## 同じ原本から作ったwheelのハッシュが異なる場合

`dcfc7aa` の clean git archive で、展開とビルドの両方に `umask 0002` を適用し、
`SOURCE_DATE_EPOCH=315532800 python -m build --wheel --no-isolation` を実行すると
同梱wheelとバイト単位で一致した（CPython 3.12.3、build 1.6.1、setuptools 84.2.1）。
`umask 0022` では全ファイルの内容が同じでも、ZIP内のファイルモードが
0664から0644に変わり、wheel全体のSHA-256が異なった。
不一致時はZIPの各ファイルの内容と権限を分けて比較する。
別環境や別のビルドツールでのバイト一致は未確認。
