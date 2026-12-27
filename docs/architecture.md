# JMA GPVの責務と拡張境界

## 最小限の分離

```text
jma_gpv_weather/
  models.py           query/result/provenance、Bounds、RemoteFile、RunSelection
  coverage.py         offline coverage型、候補初期時刻、共通の判定組立て
  cache.py            lock、raw manifest、SHA-256、検証、listing TTL
  normalized.py       xarray/h5netcdfの正規化保存・再利用
  grib.py             pygribによる読取りと矩形抽出
  interpolation.py    鉛直・水平・時間補間と格子/time bracket
  weather.py          2モデル共通の気象値補間・結果組立て
    wx.py               opt-in気圧面RH・層別雲量の要求field、補間、地表下・欠測分類
  time_utils.py       UTC/JSTと日単位window
  errors.py           GpvError、MSM互換階層、GSMの分類
  cli.py              MSM Weather query入口
  msm/
    _errors.py        共通errorをMSM境界で変換
    spec.py           MSMファイル名・予報時間・使用気圧面・offline coverage
    client.py         MSMの探索・固定・prepareと既存cache配置
    dataset.py        MSM query入口、地上風、QNH
    prepared.py       NumPy recordの検証・portable MSM snapshot
    terrain.py        MSMモデル地形
    qnh.py            既存推定QNH計算
    csv.py            MSM日単位CSVの仕様と出力
    csv_cli.py        MSM CSV入口
  gsm/
    spec.py           GSM日本域のRun・product・格子・時間列・offline coverage
    client.py         GSM探索・固定・prepare、独立cache root
    dataset.py        GSM query入口、要求検証とprovenance
  sources/
    __init__.py       DataSourceの3操作の構造的Protocol
    rish.py           RISH URL、HTTP listing、再試行・Range download
```

RISHはモデル別ファイル名を解釈しない。各clientがlistingをモデル仕様で解釈する。
source境界は`directory_url(day)`、`read_listing(url)`、`download(remote, destination)`だけ。
downloadは親directory作成・再開・atomic置換、cacheはlock・検証・hash・manifestを担当する。
RISH以外のproduction実装、registry、factory、モデル自動選択はない。

`MsmClient(cache_dir, bounds, base_url)`の既存呼出しを維持する。keyword-onlyの`source=`指定時は
そのsourceを使用し、未指定時だけ`RishSource(base_url)`を生成する。GSMも同じsource境界を使う。

MSMの`listing_urls(requirements)`は同じDataSourceのdirectory URLを返す。
async runtimeはこれを取得し、`discover_runs(requirements, listings=URLから本文へのmapping)`へ渡す。
model固有のlisting解釈・必要時刻・Run選択は引き続きMSMにある。desktopの既存listing cacheを
変更せず、取得済みmappingの経路だけで未取得entryをprocessing failureとして拒否する。

`prepare_run(..., prepared_data=MsmPreparedData(...))`はraw/NetCDF/lockへ入らず、
source identityとrecord構造を検証して、同じ必要field検証・`PreparedForecast`を使用する。
非WXのnormalized schema v1は変更しない。portable snapshotは独立したMSM schema v1（WX recordを含む場合はv2）で、
NumPy NPZとJSON metadataを使用し、pickleを読み込まない。
詳細・制限・Pyodideでの検証手順は[MSM runtime境界](msm-runtime.md)を参照。

共通GRIB読取りと正規化保存は呼出元から`pressure_levels`を受け取り、MSM/GSM定数をimportしない。
pygrib、NumPy、xarray/h5netcdfの既存処理を使い、演算順序を維持する。
`WeatherDataset`はrecord補間・provenance・結果組立てを共有する具体classであり、abstractな
モデルframeworkではない。MSMの地上風/QNHはMSM moduleに留める。

## Coverage / discovery / processing

`MsmClient.check_coverage`と`GsmClient.check_coverage`はnetwork不要の別契約。
`OUTSIDE_SPEC`、`COVERED`、`REQUIRES_HGT`を区別する。気圧面のMSL高度を固定値と仮定せず、
高度を指定した要求の実bracketはHGT取得後に確認する。
両モデルのprepared forecastは`check_altitude_coverage(query)`を公開し、共通`WeatherDataset`で
必要な全時間端・格子点・気圧面・対象fieldを検証する。全データが正常な場合だけ
`ALTITUDE_OUTSIDE_HGT_RANGE`を返し、欠測・非有限値は`SOURCE_VALUE_UNAVAILABLE`として区別する。
既存queryの値・provenance・errorは変更しない。
詳細な仕様根拠・制限・使用例は[GSM日本域の設計・調査記録](gsm-japan.md)を参照。

GSMは`GsmCoverageError`、`GsmDiscoveryError`、`GsmRunUnavailableError`、`GsmProcessingError`で
仕様外・listing失敗・実Run未発見・取得処理失敗を区別する。部分的なlisting失敗を無視して
「最新」を断言せず、discovery errorとして伝播する。どの状態にも別source/model fallbackはない。

## MSMの互換境界

`GpvError(RuntimeError)`が共通base。既存`MsmError`とそのspecific subclassを維持する。
RISHと共通GRIBは`GpvError`だけを使用する。MSMの取得/decode/CSV/地形境界で共通errorを
`MsmError`へ変換し、メッセージと元例外を保持する。既存specific errorは同一例外のまま再送出し、
既存の`ValueError`や`OSError`を追加変換しない。

MSM探索のlisting失敗集約・Run選択は従来どおり。`NoCompatibleRunError`を仕様外の判定に使わず、
新しいoffline契約で仕様上の可能性を独立して確認する。CSV CLIの終了契約も維持する。

既存MSMの値、演算順序、provenance、RunId、raw/normalized/static path、normalized key/schema v1を
維持する。MSMで使用する気圧面は従来の1000–500 hPaのままで、公式配信の全16面へ拡張しない。
新しい`SurfaceTemperatureQuery`は既存`tmp_surface`と同じ値を返す。

## Cacheとmodel識別

RunIdは初期時刻であり、モデル識別子ではない。MSMは従来のcache rootを使用し、
GSMはその配下の`gsm-japan/`を独立rootにする。raw/normalized/listing/manifest/lockを含めて分離し、
MSMの既存cacheを移設しない。両モデルともnormalized cacheを再利用する前に、
manifestの原本URL・SHA-256の組とNetCDFのSHA-256を照合する。
MSM非WXの旧manifestに`normalized_sha256`がない場合も、取得済みの原本から再生成する。

CSVの`msm_wind_YYYYMMDD_*`出力名はPython importから独立した既存ファイル契約として維持する。
package renameに関するPR #14の判断と、Issue #13で導入したモデル分離はこの境界で両立する。

## 地形とQNH

Issue #6の公式Pzs取得とIssue #8の明示opt-in TOPOは独立した判断であり、developの実装やDraft PRを
取り込まない。MSM地形未指定時は`MODEL_TERRAIN_UNAVAILABLE`のまま。DEM/MSLPへの暗黙fallbackはない。
GSMにQNHや地形取得を先行実装しない。

## Portable runtime records

MSMとGSM日本域のportable snapshotはmodel別の検証を各packageの`prepared.py`に持つ。
共通`prepared.py`はbounded ZIP/NPY codecのみを所有し、modelの予報間隔・気圧面・source互換性を判断しない。
公開契約は[MSM](msm-runtime.md)と[GSM](gsm-runtime.md)を参照。

0.7.0の[WX契約](wx.md)では、既存の上空風・気温の面数を維持したままRH/HGTを
1000–300 hPaまで取得する。WX要求時のみ`normalized/v4-wx-<要求変数>/`を使い、
全NaNのrecordと未収録recordを区別する。raw GRIBと取得元は既存経路を共有する。
旧`v3-wx-*`キャッシュは再利用せず、元GRIBを再デコードして`v4-wx-*`へ再生成する。
WX recordを含むportable snapshotはschema 2、含まないsnapshotは従来のschema 1で出力する。
新readerは両方を読み、旧readerはschema 2を拒否する。以前の節のschema v1/面数の記述は
従来の風・気温経路についての契約である。
