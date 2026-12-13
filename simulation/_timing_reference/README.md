# 固定 timing reference

取得元は同じリポジトリの commit
[44e8d6777a52ae862fca431f23fa9db36238838d](https://github.com/11kumaoka/EICTelescopeOnlineAlignment/tree/44e8d6777a52ae862fca431f23fa9db36238838d/mosaixReplayer)。
次のファイルを `mosaixReplayer/` から内容を変えずに複製した。

| 元の相対パス | SHA-256 |
| --- | --- |
| `timing_model.py` | `c01384121686bc6bd08adfcdff32dea267bc9514beae298a17cfc08f166b3691` |
| `configs/timing_assumed.json` | `81d4923283d5b99f4e22f82a377fa58fc541c5df7515f7fe7d05d4c3a1a874ec` |
| `docs/timing-model.md` | `576efcac7b372cbf4b2a583ca06d0240b5afe28a3972aa56cf641b7834e5cf97` |
| `tests/test_timing_model.py` | `ba48a895cdd8453814517fa9351d8f6e218cb50700925292bb769425e0e06f36` |

固定版の対象ファイルに個別のライセンス記載はない。プロジェクト全体のライセンスは同 revision で未選定だった。複製に際しライセンス表示は追加していない。
[同 revision の provenance 文書](https://github.com/11kumaoka/EICTelescopeOnlineAlignment/blob/44e8d6777a52ae862fca431f23fa9db36238838d/docs/PROVENANCE.md#distribution-boundary)

[`timeframe_timing.py`](../timeframe_timing.py) は
`ClockDomain.from_config`、`ClockDomain.sample`、
`ClockDomain.oscillator_ticks`、`ClockDomain.time_of_elapsed_tick`、
`ClockDomain.time_of_oscillator_tick`、`integer`、`counter_modulus` と
schema 定数を使用する。固定版の `simulate`、`write_run` は短い比較試験と参照結果の出力に使用する。
共通カーネルが統合された場合は、アダプターの参照先をそのモジュールへ更新できる。

```bash
python3 -B -m unittest discover -s simulation/_timing_reference/tests -v
python3 -B -m unittest validation.test_timeframe_timing -v
```
