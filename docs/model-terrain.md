# MSMモデル地形（Pzs）の取得・検証・更新方針

## 正本

推定QNHに使用するモデル地形の正本は、一般財団法人気象業務支援センター（JMBSC）の公式窓口から取得した、2025年5月20日00UTC以降のMSMモデル面地形標高`Pzs_FH00`元GRIB2です。

対象ファイル名は次の形式です。

```text
Z__C_RJTD_yyyyMMddhhmmss_MSM_GPV_Rjp_Glm5km_Lm1-39_Pzs_FH00_grib2.bin
```

気象庁の[技術情報第619号](https://www.data.jma.go.jp/suishin/jyouhou/pdf/619.pdf)に基づき、次を検証します。

- GRIB edition 2、資料分野0
- 地形標高Pzs：パラメータカテゴリ3、パラメータ番号33
- Lambert正角円錐図法：格子定義テンプレート3.30
- X方向817点、Y方向661点、計540,037点
- 予報時間FH00、地面または水面
- GRIB初期時刻とファイル名・source manifestの一致

[技術情報第648号](https://www.data.jma.go.jp/suishin/jyouhou/pdf/648.pdf)でモデル地形の元となる標高データセットが変更され、[実施日時のお知らせ](https://www.data.jma.go.jp/suishin/oshirase/pdf/20250509.pdf)により2025年5月20日00UTC初期値から適用されています。このリポジトリはモデル地形版`2025-05-20`だけを受け入れます。次のモデル仕様変更時は、対応版をコードレビューで明示的に追加します。

## 取得状況と利用条件

2026年7月29日、JMBSC配信事業部（`haisin@jmbsc.or.jp`）へ、更新後の`Pzs_FH00`単体サンプルの提供と、元GRIB2をGitHub Private Repositoryへ同梱する条件を照会しました。

2026年7月30日のJMBSC配信事業部からの書面回答で、次の点を確認しました。

- 提供可能なサンプルは2023年9月13日00UTC初期値の約11GBのデータで、利用者が送付した電子媒体にコピーして返送する方式です。第648号の地形更新後のサンプルは提供できないとの回答でした。
- JMBSC独自の利用規定は設けておらず、配信される数値データは自由に利用できるとの説明がありました。参考資料として[気象庁ホームページの利用ルール](https://www.jma.go.jp/jma/kishou/info/coment.html)が示されています。

2026年12月19日に公開資料を再確認した結果、更新後のPzsの正規取得経路として、以下が確認できました。

- [気象庁クラウド環境](https://www.jmbsc.or.jp/jp/online/x-online0.html)は申込みを必要とし、MSMモデル面データはブラウザまたは提供APIでダウンロードできます。保存期間は過去半年分です。
- [クラウドのデータ種別一覧](https://www.jmbsc.or.jp/jp/online/cloud/C_datalist.pdf)のデータ種別ID `04_010001_010001` に標高・海陸比・緯度・経度が含まれます。第619号別紙1によればPzsは独立したGRIB2ファイルで、仕様上のサイズは1,080,262バイトです。
- [クラウドの情報提供負担金](https://www.jmbsc.or.jp/jp/online/c-onlineC.html)（2026年8月27日更新）は、新規開設50,000円、月額基本4,200円、情報1種類1,000円、ID1件3,000円、ダウンロード1GBあたり30円です。金額は税別です。基本負担金の免除がない新規契約で1事業所・1種類・1 IDを1か月利用した場合の固定費は58,200円で、取得量に応じた費用が加わります。利用者都合の設定変更は1回10,000円です。

契約を伴わないPzs単品購入の可否、契約上の最低利用期間・解約条件、実際の利用契約におけるPrivate Repositoryへの同梱条件は未確定です。気象庁クラウドへのログインおよびPzsの実取得も未実施です。正式な利用条件が確定するまで元GRIB2および確定manifestはリポジトリへ同梱しません。取得経路と利用条件の最終決定、元GRIB2と確定manifestの同梱、公式Pzsによるcache生成とQNHの実データ検証は引き続き[Issue #6](https://github.com/Yuto-24/jma-gpv-weather/issues/6)の残件です。

以下は代用品として使用しません。

- 公開サンプルZIP内の`Pqc`など、Pzs以外の気象要素
- 等緯度経度格子へ内挿された`TOPO.MSM_5K`
- 外部DEM
- LsurfのMSLPその他の地形ではない要素

地形が用意されていないときは、推定QNHを`MODEL_TERRAIN_UNAVAILABLE`として返します。暗黙のフォールバックはありません。

## Source manifest

[source-manifest.example.json](source-manifest.example.json)を複製し、JMBSCから取得した情報と書面回答に基づいて全placeholderを置換します。manifestには次を記録します。

- 元GRIB2のファイル名、SHA-256、初期時刻
- モデル地形版`2025-05-20`
- 公式取得元と取得日時
- Private Repository同梱可否
- 利用・再配布条件と根拠資料
- 技術情報第619号・第648号

`private_repository_bundling`は`permitted`または`prohibited`です。`permitted`は、JMBSCから同梱許可を得た場合だけ設定します。

## Cache生成

元GRIB2を実行環境へ配置し、次を実行します。

```bash
msm-weather prepare-terrain \
  --input-grib /secure/path/Z__C_RJTD_yyyyMMddhhmmss_MSM_GPV_Rjp_Glm5km_Lm1-39_Pzs_FH00_grib2.bin \
  --source-manifest /secure/path/source-manifest.json \
  --output data/static/model-terrain/v2/terrain.npz
```

検証はSHA-256、Pzs識別値、Lambert格子、初期時刻の順に行われ、不一致の場合はNPZを生成しません。cacheには九州範囲と補間に必要な周辺格子だけを、元のLambert格子のまま保存します。

cache schema v2は公式取得元、元GRIB SHA-256、初期時刻、モデル地形版、source manifest SHA-256、利用条件への参照をNPZ内metadataとJSON sidecarへ保存します。QNH結果には同じprovenanceが含まれます。schema v1 cacheは後方互換のため読み込めますが、v2として再保存せず、公式元GRIBとmanifestから再生成してください。

## 検証

通常の単体試験：

```bash
pytest -q
```

公式Pzsによるcache生成試験：

```bash
MSM_PZS_GRIB=/secure/path/Pzs_FH00_grib2.bin \
MSM_PZS_MANIFEST=/secure/path/source-manifest.json \
pytest -q -m real_data tests/test_real_data.py::test_official_pzs_prepares_finite_kyushu_cache
```

RISH固定Run `2026-07-27 12Z / Lsurf FH00-15`と宮崎空港付近（31.877N、131.449E、標高6m）を使うQNH試験：

```bash
MSM_PZS_GRIB=/secure/path/Pzs_FH00_grib2.bin \
MSM_PZS_MANIFEST=/secure/path/source-manifest.json \
MSM_RUN_REAL_DATA=1 \
pytest -q -m real_data tests/test_real_data.py::test_pinned_rish_run_produces_qnh_with_pzs_provenance
```

固定Runのダウンロードcacheは既定で`data/real-test`に保存されます。`MSM_REAL_DATA_CACHE`で別の保存先を指定できます。
