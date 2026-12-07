from datetime import datetime, date as Date, time as Time, timezone
from zoneinfo import ZoneInfo
from threading import RLock
from typing import Literal

import swisseph as swe

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field


APP_VERSION = "0.1.0"

app = FastAPI(
    title="Jyotish Darshana Pro API",
    description="Vedic astrology calculation API",
    version=APP_VERSION
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://jyothishyadarshana.blogspot.com",
        "https://www.jyothishyadarshana.blogspot.com",
        "http://localhost:8000",
        "*"  # Allow all for testing
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"]
)

CALC_LOCK = RLock()

SIGNS = [
    "Aries", "Taurus", "Gemini", "Cancer",
    "Leo", "Virgo", "Libra", "Scorpio",
    "Sagittarius", "Capricorn", "Aquarius", "Pisces"
]

NAKSHATRAS = [
    "Ashwini", "Bharani", "Krittika", "Rohini",
    "Mrigashira", "Ardra", "Punarvasu", "Pushya",
    "Ashlesha", "Magha", "Purva Phalguni", "Uttara Phalguni",
    "Hasta", "Chitra", "Swati", "Vishakha",
    "Anuradha", "Jyeshtha", "Mula", "Purva Ashadha",
    "Uttara Ashadha", "Shravana", "Dhanishta", "Shatabhisha",
    "Purva Bhadrapada", "Uttara Bhadrapada", "Revati"
]

PLANETS = [
    ("Sun", swe.SUN),
    ("Moon", swe.MOON),
    ("Mars", swe.MARS),
    ("Mercury", swe.MERCURY),
    ("Jupiter", swe.JUPITER),
    ("Venus", swe.VENUS),
    ("Saturn", swe.SATURN),
    ("Rahu", swe.MEAN_NODE)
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


def zodiac_position(longitude: float) -> dict:
    longitude = normalize(longitude)

    sign_index = int(longitude // 30)
    within_sign = longitude % 30

    nak_length = 360.0 / 27.0
    nak_index = int(longitude // nak_length)
    within_nak = longitude % nak_length

    pada = int(within_nak / (nak_length / 4.0)) + 1

    return {
        "longitude": round(longitude, 8),
        "sign": SIGNS[sign_index],
        "sign_number": sign_index + 1,
        "degrees_in_sign": round(within_sign, 6),
        "nakshatra": NAKSHATRAS[nak_index],
        "nakshatra_number": nak_index + 1,
        "pada": pada
    }


def calculate_chart(data: ChartRequest) -> dict:
    try:
        local_zone = ZoneInfo(data.timezone)
    except Exception:
        raise HTTPException(
            status_code=422,
            detail="Invalid time zone. Use a valid IANA time zone such as Asia/Kolkata."
        )

    # FIXED: Properly handle timezone conversion
    # Create naive datetime first, then localize it
    naive_datetime = datetime.combine(data.date, data.time)
    local_datetime = naive_datetime.replace(tzinfo=local_zone)
    
    # Convert to UTC
    utc_datetime = local_datetime.astimezone(timezone.utc)

    # Calculate Julian Day using UTC time
    hour_decimal = (
        utc_datetime.hour
        + utc_datetime.minute / 60.0
        + utc_datetime.second / 3600.0
        + utc_datetime.microsecond / 3600000000.0
    )

    jd_ut = swe.julday(
        utc_datetime.year,
        utc_datetime.month,
        utc_datetime.day,
        hour_decimal,
        swe.GREG_CAL
    )

    with CALC_LOCK:
        try:
            # Set Lahiri Ayanamsha
            swe.set_sid_mode(swe.SIDM_LAHIRI)

            flags = (
                swe.FLG_SWIEPH
                | swe.FLG_SPEED
                | swe.FLG_SIDEREAL
            )

            ayanamsha_value = swe.get_ayanamsa_ut(jd_ut)

            planetary_results = {}

            for name, planet_id in PLANETS:
                coordinates, returned_flags = swe.calc_ut(
                    jd_ut,
                    planet_id,
                    flags
                )

                longitude = normalize(coordinates[0])
                speed = coordinates[3]

                result = zodiac_position(longitude)

                result["latitude"] = round(coordinates[1], 8)
                result["speed_degrees_per_day"] = round(speed, 8)
                result["retrograde"] = (
                    speed < 0
                    if name in [
                        "Mercury", "Venus", "Mars",
                        "Jupiter", "Saturn"
                    ]
                    else None
                )

                planetary_results[name] = result

            # Ketu is opposite to Rahu
            rahu_longitude = planetary_results["Rahu"]["longitude"]
            ketu_longitude = normalize(rahu_longitude + 180.0)

            ketu_result = zodiac_position(ketu_longitude)
            ketu_result["latitude"] = None
            ketu_result["speed_degrees_per_day"] = None
            ketu_result["retrograde"] = None

            planetary_results["Ketu"] = ketu_result

            # Calculate houses
            house_code = (
                b"W"
                if data.house_system == "whole_sign"
                else b"P"
            )

            try:
                cusps, ascmc = swe.houses_ex(
                    jd_ut,
                    data.latitude,
                    data.longitude,
                    hsys=house_code,
                    flags=swe.FLG_SIDEREAL
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "House calculation failed for this location "
                        "or house system: " + str(exc)
                    )
                )

            ascendant = zodiac_position(ascmc[0])
            midheaven = zodiac_position(ascmc[1])

            house_results = []

            for index, cusp in enumerate(cusps):
                house_results.append({
                    "house": index + 1,
                    **zodiac_position(cusp)
                })

            # FIXED: Return lagna field for frontend compatibility
            return {
                "success": True,
                "app": "Jyotish Darshana Pro",
                "version": APP_VERSION,
                "mode": data.mode,
                "name": data.name,  # Added for frontend
                "native_name": data.name,
                "place": data.place,
                "date": data.date.isoformat(),  # Added for frontend
                "time": data.time.isoformat(),  # Added for frontend
                "local_datetime": local_datetime.isoformat(),
                "utc_datetime": utc_datetime.isoformat(),
                "julian_day_ut": round(jd_ut, 8),
                "calculation": {
                    "ephemeris": "Swiss Ephemeris",
                    "zodiac": "Sidereal",
                    "ayanamsha": "Lahiri",
                    "ayanamsha_degrees": round(ayanamsha_value, 8),
                    "node_type": "Mean Rahu and derived Ketu",
                    "house_system": data.house_system
                },
                "lagna": ascendant,  # FIXED: Added lagna field
                "ascendant": ascendant,
                "midheaven": midheaven,
                "planets": planetary_results,
                "houses": house_results
            }

        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail="Calculation error: " + str(exc)
            )


@app.get("/")
def home():
    return {
        "app": "Jyotish Darshana Pro",
        "version": APP_VERSION,
        "status": "running",
        "message": "Vedic astrology calculation API"
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "app": "Jyotish Darshana Pro",
        "version": APP_VERSION
    }


@app.post("/api/calculate")
def calculate(request: ChartRequest):
    return calculate_chart(request)
