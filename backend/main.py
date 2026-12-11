from datetime import datetime, date as Date, time as Time, timezone
from zoneinfo import ZoneInfo
from threading import RLock
from typing import Literal
import os

import swisseph as swe
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

APP_VERSION = "0.3.0"

app = FastAPI(
    title="Jyotish Darshana Pro API",
    description="Vedic astrology API with Sub-Lord and Cusp support",
    version=APP_VERSION
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

CALC_LOCK = RLock()

SIGNS = ["Aries","Taurus","Gemini","Cancer","Leo","Virgo","Libra","Scorpio","Sagittarius","Capricorn","Aquarius","Pisces"]

NAKSHATRAS = ["Ashwini","Bharani","Krittika","Rohini","Mrigashira","Ardra","Punarvasu","Pushya","Ashlesha","Magha","Purva Phalguni","Uttara Phalguni","Hasta","Chitra","Swati","Vishakha","Anuradha","Jyeshtha","Mula","Purva Ashadha","Uttara Ashadha","Shravana","Dhanishta","Shatabhisha","Purva Bhadrapada","Uttara Bhadrapada","Revati"]

VIMSHOTTARI_YEARS = {"Ketu":7,"Venus":20,"Sun":6,"Moon":10,"Mars":7,"Rahu":18,"Jupiter":16,"Saturn":19,"Mercury":17}
DASHA_ORDER = ["Ketu","Venus","Sun","Moon","Mars","Rahu","Jupiter","Saturn","Mercury"]
NAKSHATRA_LORDS = ["Ketu","Venus","Sun","Moon","Mars","Rahu","Jupiter","Saturn","Mercury"] * 3

PLANETS = [
    ("Sun", swe.SUN), ("Moon", swe.MOON), ("Mars", swe.MARS),
    ("Mercury", swe.MERCURY), ("Jupiter", swe.JUPITER),
    ("Venus", swe.VENUS), ("Saturn", swe.SATURN), ("Rahu", swe.MEAN_NODE)
]


class ChartRequest(BaseModel):
    mode: Literal["birth", "prashna"] = "birth"
    name: str = ""
    date: Date
    time: Time
    place: str = Field(min_length=1, max_length=150)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    timezone: str = "Asia/Kolkata"
    ayanamsha: Literal["lahiri"] = "lahiri"
    house_system: Literal["whole_sign", "placidus"] = "whole_sign"


def normalize(degrees: float) -> float:
    return degrees % 360.0


def get_sub_lord(longitude: float) -> dict:
    lon = normalize(longitude)
    nak_size = 360.0 / 27.0
    nak_index = int(lon // nak_size)
    pos_in_nak = lon % nak_size
    start_lord = NAKSHATRA_LORDS[nak_index]
    start_idx = DASHA_ORDER.index(start_lord)
    cumulative = 0.0
    for i in range(9):
        lord = DASHA_ORDER[(start_idx + i) % 9]
        span = (VIMSHOTTARI_YEARS[lord] / 120.0) * nak_size
        if pos_in_nak < cumulative + span:
            return {"sub_lord": lord}
        cumulative += span
    return {"sub_lord": start_lord}


def zodiac_position(longitude: float) -> dict:
    longitude = normalize(longitude)
    sign_index = int(longitude // 30)
    within_sign = longitude % 30
    nak_length = 360.0 / 27.0
    nak_index = int(longitude // nak_length)
    within_nak = longitude % nak_length
    pada = int(within_nak / (nak_length / 4.0)) + 1
    sub = get_sub_lord(longitude)
    return {
        "longitude": round(longitude, 8),
        "sign": SIGNS[sign_index],
        "sign_number": sign_index + 1,
        "degrees_in_sign": round(within_sign, 6),
        "nakshatra": NAKSHATRAS[nak_index],
        "nakshatra_number": nak_index + 1,
        "pada": pada,
        "sub_lord": sub["sub_lord"]
    }


def calc_vimshottari(moon_lon: float, birth_dt: datetime) -> dict:
    nak_size = 360.0 / 27.0
    nak_index = int(moon_lon // nak_size)
    pos_in_nak = moon_lon % nak_size
    lord = NAKSHATRA_LORDS[nak_index]
    lord_idx = DASHA_ORDER.index(lord)
    elapsed = pos_in_nak / nak_size
    total = VIMSHOTTARI_YEARS[lord]
    balance = total * (1 - elapsed)

    antars = []
    remaining = balance
    for i in range(9):
        al = DASHA_ORDER[(lord_idx + i) % 9]
        ay = (VIMSHOTTARI_YEARS[al] / 120.0) * total
        if remaining <= 0:
            break
        actual = min(ay, remaining)
        antars.append({"lord": al, "years": round(actual, 2)})
        remaining -= actual

    end_dt = birth_dt.replace()
    end_dt = end_dt.replace(year=end_dt.year + int(balance))

    return {
        "mahadasha": lord,
        "balance_years": round(balance, 2),
        "mahadasha_end": end_dt.isoformat(),
        "antardashas": antars
    }


def calculate_chart(data: ChartRequest) -> dict:
    try:
        local_zone = ZoneInfo(data.timezone)
    except Exception:
        raise HTTPException(status_code=422, detail="Invalid timezone.")

    naive = datetime.combine(data.date, data.time)
    local_dt = naive.replace(tzinfo=local_zone)
    utc_dt = local_dt.astimezone(timezone.utc)

    hour_dec = (utc_dt.hour + utc_dt.minute/60.0 +
                utc_dt.second/3600.0 + utc_dt.microsecond/3600000000.0)
    jd = swe.julday(utc_dt.year, utc_dt.month, utc_dt.day, hour_dec, swe.GREG_CAL)

    with CALC_LOCK:
        try:
            swe.set_sid_mode(swe.SIDM_LAHIRI)
            flags = swe.FLG_SWIEPH | swe.FLG_SPEED | swe.FLG_SIDEREAL
            ayan = swe.get_ayanamsa_ut(jd)
            planets = {}

            for name, pid in PLANETS:
                coords, _ = swe.calc_ut(jd, pid, flags)
                lon = normalize(coords[0])
                pos = zodiac_position(lon)
                pos["latitude"] = round(coords[1], 8)
                pos["speed"] = round(coords[3], 8)
                pos["retrograde"] = coords[3] < 0 if name in ["Mercury","Venus","Mars","Jupiter","Saturn"] else None
                planets[name] = pos

            rahu_lon = planets["Rahu"]["longitude"]
            ketu_lon = normalize(rahu_lon + 180.0)
            ketu = zodiac_position(ketu_lon)
            ketu["latitude"] = None
            ketu["speed"] = None
            ketu["retrograde"] = None
            planets["Ketu"] = ketu

            hcode = b"W" if data.house_system == "whole_sign" else b"P"
            cusps, ascmc = swe.houses_ex(jd, data.latitude, data.longitude, hsys=hcode, flags=swe.FLG_SIDEREAL)

            asc = zodiac_position(ascmc[0])
            mc = zodiac_position(ascmc[1])

            houses = []
            for i, c in enumerate(cusps):
                hp = zodiac_position(c)
                hp["house"] = i + 1
                houses.append(hp)

            dasha = calc_vimshottari(planets["Moon"]["longitude"], local_dt)

            return {
                "success": True,
                "app": "Jyotish Darshana Pro",
                "version": APP_VERSION,
                "mode": data.mode,
                "name": data.name,
                "place": data.place,
                "date": data.date.isoformat(),
                "time": data.time.isoformat(),
                "birth_date": local_dt.isoformat(),
                "lagna": asc,
                "ascendant": asc,
                "midheaven": mc,
                "planets": planets,
                "houses": houses,
                "dasha": dasha,
                "calculation": {
                    "ephemeris": "Swiss Ephemeris",
                    "ayanamsha": "Lahiri",
                    "ayanamsha_degrees": round(ayan, 8),
                    "house_system": data.house_system
                }
            }
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))


@app.get("/")
def home():
    return {"app": "Jyotish Darshana Pro", "version": APP_VERSION, "status": "running"}


@app.get("/health")
def health():
    return {"status": "ok", "app": "Jyotish Darshana Pro", "version": APP_VERSION}


@app.post("/api/calculate")
def calculate(request: ChartRequest):
    return calculate_chart(request)


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
