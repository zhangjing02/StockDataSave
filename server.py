import os
import json
from datetime import datetime
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

import run_lower_shadow_scan as ls
import run_czsc_v1_benchmark as v1
import run_czsc_v2_benchmark as v2
import run_czsc_v3_benchmark as v3
import run_czsc_v4_benchmark as v4
import run_czsc_v5_benchmark as v5
import run_czsc_v6_benchmark as v6

app = FastAPI(title="Chanlun Quant Server")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


async def calculate_signals(symbol: str, tf: str, config: dict | None = None):
    csv_path = os.path.join("data", f"{symbol}_{tf}.csv")
    if not os.path.exists(csv_path):
        return {"error": f"Data file {csv_path} not found"}

    try:
        bars = ls.load_bars_csv(csv_path)
        if not bars:
            return {"error": "Empty data"}

        cfg = config or {}
        stage = cfg.get("stage", "v1")
        if stage == "v6":
            preset_id = cfg.get("v6_preset", "v6e_full_czsc")
            preset = v6.V6_PRESET_MAP.get(preset_id, v6.V6_PRESETS[-1])
            sim = v6.simulate_czsc_v6(bars, preset["config"])
            markers = []
            for s in sim["signals"]:
                is_buy = s["direction"] == "buy"
                markers.append({
                    "time": s["confirm_date"],
                    "position": "belowBar" if is_buy else "aboveBar",
                    "color": "#00FFD1" if is_buy else "#FF5E5E",
                    "shape": "arrowUp" if is_buy else "arrowDown",
                    "text": "B·入场" if is_buy else f"S·{s['sub_tag']}",
                    "type": "BuyV6" if is_buy else "SellV6",
                    "sub_tag": s["sub_tag"],
                    "size": 1,
                })
            return {
                "symbol": symbol,
                "interval": tf,
                "stage": "v6",
                "v6_preset": preset["id"],
                "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "bi": sim["bis"],
                "ubi": sim["ubi"],
                "wk_zs": sim["wk_zss"],
                "trades": sim["trades"],
                "exit_counts": sim["exit_counts"],
                "markers": markers,
            }

        if stage == "v5":
            method_id = cfg.get("v5_method", "v5b_wk_trend_d_bs")
            res = v5.analyze_czsc_v5(bars, method_id=method_id)
            meta = v5.V5_PRESET_MAP[method_id]
            markers = []
            for s in res["signals"]:
                is_buy = s["direction"] == "buy"
                markers.append({
                    "time": s["confirm_date"],
                    "peak_time": s["peak_date"],
                    "position": "belowBar" if is_buy else "aboveBar",
                    "color": "#00FFD1" if is_buy else "#FF5E5E",
                    "shape": "arrowUp" if is_buy else "arrowDown",
                    "text": f"{'B' if is_buy else 'S'}·{meta['short_tag']}",
                    "type": "BuyV5_Confirmed" if is_buy else "SellV5_Confirmed",
                    "sub_tag": s["sub_tag"],
                    "lag_bars": s["lag_bars"],
                    "bi_broken_later": s["bi_broken_later"],
                    "size": 1,
                })
            return {
                "symbol": symbol,
                "interval": tf,
                "stage": "v5",
                "v5_method": method_id,
                "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "bi": res["bis"],
                "ubi": res["ubi"],
                "wk_zs": res["wk_zss"],
                "markers": markers,
            }

        if stage == "v4":
            method_id = cfg.get("v4_method", "v4b_vol_bs2")
            res = v4.analyze_czsc_v4(bars, method_id=method_id)
            meta = v4.V4_PRESET_MAP[method_id]
            markers = []
            for s in res["signals"]:
                is_buy = s["direction"] == "buy"
                markers.append({
                    "time": s["confirm_date"],
                    "peak_time": s["peak_date"],
                    "position": "belowBar" if is_buy else "aboveBar",
                    "color": "#00FFD1" if is_buy else "#FF5E5E",
                    "shape": "arrowUp" if is_buy else "arrowDown",
                    "text": f"{'B' if is_buy else 'S'}·{meta['short_tag']}",
                    "type": "BuyV4_Confirmed" if is_buy else "SellV4_Confirmed",
                    "sub_tag": s["sub_tag"],
                    "lag_bars": s["lag_bars"],
                    "bi_broken_later": s["bi_broken_later"],
                    "size": 1,
                })
            return {
                "symbol": symbol,
                "interval": tf,
                "stage": "v4",
                "v4_method": method_id,
                "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "bi": res["bis"],
                "ubi": res["ubi"],
                "zs": res["zss"],
                "markers": markers,
            }

        if stage == "v3":
            method_id = cfg.get("v3_method", "v3e_three_bi")
            res = v3.analyze_czsc_v3(bars, method_id=method_id)
            markers = []
            for s in res["signals"]:
                is_buy = s["direction"] == "buy"
                markers.append({
                    "time": s["confirm_date"],
                    "peak_time": s["peak_date"],
                    "position": "belowBar" if is_buy else "aboveBar",
                    "color": "#00FFD1" if is_buy else "#FF5E5E",
                    "shape": "arrowUp" if is_buy else "arrowDown",
                    "text": f"{'B' if is_buy else 'S'}·{s['sub_tag']}",
                    "type": "BuyV3_Confirmed" if is_buy else "SellV3_Confirmed",
                    "sub_tag": s["sub_tag"],
                    "lag_bars": s["lag_bars"],
                    "bi_broken_later": s["bi_broken_later"],
                    "size": 1,
                })
            return {
                "symbol": symbol,
                "interval": tf,
                "stage": "v3",
                "v3_method": method_id,
                "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "bi": res["bis"],
                "ubi": res["ubi"],
                "zs": res["zss"],
                "markers": markers,
            }

        if stage == "v2":
            method_id = cfg.get("v2_method", "v2a_pause")
            res = v2.analyze_czsc_v2(bars, method_id=method_id)
            meta = v2.V2_PRESET_MAP[method_id]
            markers = []
            for s in res["signals"]:
                is_buy = s["direction"] == "buy"
                short_label = s["sub_tag"] if method_id == "v2d_mini_zs" else meta["short_tag"]
                markers.append({
                    "time": s["confirm_date"],
                    "peak_time": s["peak_date"],
                    "position": "belowBar" if is_buy else "aboveBar",
                    "color": "#00FFD1" if is_buy else "#FF5E5E",
                    "shape": "arrowUp" if is_buy else "arrowDown",
                    "text": f"{'B' if is_buy else 'S'}·{short_label}",
                    "type": "BuyV2_Confirmed" if is_buy else "SellV2_Confirmed",
                    "sub_tag": s["sub_tag"],
                    "lag_bars": s["lag_bars"],
                    "bi_broken_later": s["bi_broken_later"],
                    "size": 1,
                })
            return {
                "symbol": symbol,
                "interval": tf,
                "stage": "v2",
                "v2_method": method_id,
                "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "bi": res["bis"],
                "ubi": res["ubi"],
                "markers": markers,
            }

        res = v1.analyze_czsc_v1(bars, cfg)
        markers = []
        for s in res["signals"]:
            is_buy = s["direction"] == "buy"
            markers.append({
                "time": s["confirm_date"],
                "peak_time": s["peak_date"],
                "position": "belowBar" if is_buy else "aboveBar",
                "color": "#00FFD1" if is_buy else "#FF5E5E",
                "shape": "arrowUp" if is_buy else "arrowDown",
                "text": f"{'B' if is_buy else 'S'}({s['fx_power']})",
                "type": "Buy1_Confirmed" if is_buy else "Sell1_Confirmed",
                "fx_power": s["fx_power"],
                "lag_bars": s["lag_bars"],
                "bi_broken_later": s["bi_broken_later"],
                "size": 1,
            })

        return {
            "symbol": symbol,
            "interval": tf,
            "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "config": res["config"],
            "bi": res["bis"],
            "ubi": res["ubi"],
            "markers": markers,
        }
    except Exception as e:
        return {"error": str(e)}


@app.post("/api/run_strategy")
async def run_strategy(request: Request):
    payload = await request.json()
    symbol = payload.get("symbol", "AAPL")
    tf = payload.get("timeframe", "1d")
    cfg = {
        "stage": payload.get("stage", "v1"),
        "v2_method": payload.get("v2_method", "v2a_pause"),
        "v3_method": payload.get("v3_method", "v3e_three_bi"),
        "v4_method": payload.get("v4_method", "v4b_vol_bs2"),
        "v5_method": payload.get("v5_method", "v5b_wk_trend_d_bs"),
        "v6_preset": payload.get("v6_preset", "v6e_full_czsc"),
        "enable_include": payload.get("enable_include", True),
        "min_bi_len": payload.get("min_bi_len", 6),
        "fx_strength": payload.get("fx_strength", "all"),
    }

    result = await calculate_signals(symbol, tf, cfg)
    if "error" in result:
        return JSONResponse(status_code=400, content={"message": result["error"]})

    return JSONResponse(content={"status": "success", "data": result})


# Mount the static directory (the current working directory)
app.mount("/", StaticFiles(directory=".", html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="0.0.0.0", port=8000, reload=True)
