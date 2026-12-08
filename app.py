"""校園生活揪團趣｜整合瀏覽器定位、OpenStreetMap 選點、地標自動查詢與關鍵字／額滿過濾。"""
from datetime import date, time
import math
import os
import threading
from time import monotonic, sleep
from urllib.parse import quote_plus

import folium
import requests
import streamlit as st
from streamlit_folium import st_folium
from streamlit_geolocation import streamlit_geolocation

st.set_page_config(page_title="校園生活揪團趣", page_icon="🎓", layout="wide")

CATEGORIES = ["美食探店", "運動約戰", "校園活動", "讀書與專題", "共乘拼車"]
MAP_START = [25.0173, 121.5398]  # 臺大／公館校園生活圈

DEMO = [
    {
        "id": "D001",
        "title": "班級聚餐",
        "category": "美食探店",
        "date": "2026-12-22",
        "time": "19:00",
        "place": "公館商圈主題餐廳",
        "address": "台北市中正區羅斯福路四段136巷",
        "lat": 25.0139,
        "lng": 121.5356,
        "capacity": 30,
        "joined": 1,
        "host": "小宇",
        "joined_names": ["小宇"],
    },
    {
        "id": "D002",
        "title": "下課打排球",
        "category": "運動約戰",
        "date": "2026-12-23",
        "time": "18:00",
        "place": "綜合體育館排球場",
        "address": "台北市大安區辛亥路二段29號",
        "lat": 25.0218,
        "lng": 121.5355,
        "capacity": 15,
        "joined": 1,
        "host": "阿凱",
        "joined_names": ["阿凱"],
    },
    {
        "id": "D003",
        "title": "學校演唱會",
        "category": "校園活動",
        "date": "2026-12-24",
        "time": "18:30",
        "place": "綜合體育館主場館",
        "address": "台北市大安區羅斯福路四段1號",
        "lat": 25.0174,
        "lng": 121.5405,
        "capacity": 100,
        "joined": 1,
        "host": "敏敏",
        "joined_names": ["敏敏"],
    },
]


def secret(name: str) -> str:
    """從 Streamlit Secrets 或環境變數讀取設定值。"""
    try:
        return str(st.secrets.get(name, "")).strip()
    except Exception:
        return os.getenv(name, "").strip()


URL = secret("GAS_WEB_APP_URL")
TOKEN = secret("GAS_API_TOKEN") or secret("API_TOKEN")


def init_session_state() -> None:
    """初始化頁面所需的 Session State 預設值。"""
    if "demo_events" not in st.session_state:
        st.session_state.demo_events = [dict(item) for item in DEMO]
    if "demo_joins" not in st.session_state:
        st.session_state.demo_joins = [
            {"eventId": item["id"], "name": name}
            for item in DEMO
            for name in item.get("joined_names", [item["host"]])
        ]
    defaults = {
        "pick_lat": MAP_START[0],
        "pick_lng": MAP_START[1],
        "picked": False,
        "handled_click": None,
        "map_center": MAP_START[:],
        "map_zoom": 15,
        "map_key_id": 0,
        "place": "",
        "address": "",
        "geocode_status": None,
        "origin_lat": None,
        "origin_lng": None,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value
    if st.session_state.pop("clear_location_fields", False):
        st.session_state.place = ""
        st.session_state.address = ""
        st.session_state.geocode_status = None


@st.cache_resource
def get_nominatim_rate_state() -> dict:
    """跨工作階段共用的 Nominatim 速率限制狀態（每秒最多 1 次請求）。"""
    return {"lock": threading.Lock(), "last_ts": 0.0}


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_nominatim_reverse(lat_rounded: float, lng_rounded: float) -> dict:
    """呼叫 OpenStreetMap Nominatim 進行反向地理編碼（遵守每秒最多 1 次與署名規範）。"""
    state = get_nominatim_rate_state()
    with state["lock"]:
        elapsed = monotonic() - state["last_ts"]
        if elapsed < 1.05:
            sleep(1.05 - elapsed)
        response = requests.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={
                "format": "jsonv2",
                "lat": lat_rounded,
                "lon": lng_rounded,
                "zoom": 18,
                "addressdetails": 1,
                "accept-language": "zh-TW,zh,en",
            },
            headers={
                "User-Agent": "CampusGatheringApp/1.0 (Streamlit Educational Project)",
            },
            timeout=6,
        )
        state["last_ts"] = monotonic()
        response.raise_for_status()
        return response.json()


def parse_nominatim_result(data: dict) -> tuple[str, str]:
    """從 Nominatim 回傳資料整理出建議地標名稱與精簡地址。"""
    addr = data.get("address") or {}
    place_candidates = [
        data.get("name"),
        addr.get("amenity"),
        addr.get("leisure"),
        addr.get("building"),
        addr.get("shop"),
        addr.get("tourism"),
        addr.get("sport"),
        addr.get("university"),
        addr.get("college"),
        addr.get("school"),
        addr.get("park"),
        addr.get("railway"),
        addr.get("station"),
        addr.get("road"),
        addr.get("neighbourhood"),
        addr.get("suburb"),
    ]
    suggested_place = next((str(v).strip() for v in place_candidates if v and str(v).strip()), "")

    parts = []
    for candidates in (
        (addr.get("city"), addr.get("county")),
        (addr.get("district"), addr.get("town"), addr.get("city_district"), addr.get("suburb")),
        (addr.get("road"), addr.get("pedestrian"), addr.get("footway"), addr.get("path")),
        (addr.get("house_number"),),
    ):
        val = next((str(c).strip() for c in candidates if c and str(c).strip()), "")
        if val and val not in parts:
            parts.append(val)

    suggested_address = "".join(parts) if parts else str(data.get("display_name") or "").strip()
    return suggested_place, suggested_address


def reverse_geocode_osm(lat: float, lng: float) -> tuple[str, str]:
    """依點擊座標查詢 OSM 建議地標與地址。"""
    data = fetch_nominatim_reverse(round(lat, 5), round(lng, 5))
    return parse_nominatim_result(data)


def request_api(endpoint: str, token: str, payload: dict) -> dict:
    """呼叫 GAS Web App API 並驗證回應格式。"""
    response = requests.post(endpoint, json={**payload, "token": token}, timeout=20)
    response.raise_for_status()
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError("GAS 回傳的不是 JSON，請檢查部署存取權與 /exec 網址") from exc
    if data.get("status") != "ok":
        raise RuntimeError(data.get("message") or data.get("error") or "GAS 回傳錯誤")
    return data


def gas_post(payload: dict) -> dict:
    return request_api(URL, TOKEN, payload)


@st.cache_data(ttl=20)
def fetch_events(endpoint: str, token: str) -> list[dict]:
    return request_api(endpoint, token, {"action": "listEvents"}).get("events", [])


def get_events() -> list[dict]:
    """回傳 DEMO 示範活動清單（若已設定 GAS 也會一併帶入）。"""
    demo_list = [dict(item) for item in st.session_state.demo_events]
    if URL:
        if not TOKEN:
            raise RuntimeError("請設定 GAS_API_TOKEN")
        cloud_list = [dict(item) for item in fetch_events(URL, TOKEN)]
        existing_ids = {str(row.get("id")) for row in demo_list}
        merged = demo_list + [row for row in cloud_list if str(row.get("id")) not in existing_ids]
        return merged
    return demo_list


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Haversine 公式：兩點間地表直線距離（公里），非道路里程。"""
    earth_km = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    value = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * earth_km * math.asin(math.sqrt(value))


def compute_distance(origin_lat, origin_lng, item: dict):
    """計算活動與出發點的直線距離；缺座標或尚未定位時回傳 None。"""
    if origin_lat is None or origin_lng is None:
        return None
    lat, lng = item.get("lat"), item.get("lng")
    if lat is None or lng is None or lat == "" or lng == "":
        return None
    try:
        return distance_km(origin_lat, origin_lng, float(lat), float(lng))
    except (TypeError, ValueError):
        return None


def is_event_full(item: dict) -> bool:
    """判斷活動是否已額滿。"""
    joined = int(item.get("joined") or 0)
    capacity = int(item.get("capacity") or 0)
    return capacity > 0 and joined >= capacity


def filter_events(
    events: list[dict],
    origin_lat,
    origin_lng,
    category_filter: str,
    max_km: int,
    include_unknown: bool,
    keyword: str,
    hide_full: bool,
) -> list[dict]:
    """依類別、距離、關鍵字與額滿狀態篩選並排序活動。"""
    needle = keyword.strip().casefold()
    shown = []
    for item in events:
        item["distance"] = compute_distance(origin_lat, origin_lng, item)

        if category_filter != "全部" and item.get("category") != category_filter:
            continue
        if hide_full and is_event_full(item):
            continue
        if needle:
            searchable = " ".join(
                str(item.get(field, "")) for field in ("title", "place", "address", "host", "category")
            ).casefold()
            if needle not in searchable:
                continue

        if item["distance"] is None:
            if include_unknown:
                shown.append(item)
        elif item["distance"] <= max_km:
            shown.append(item)

    shown.sort(key=lambda row: row["distance"] if row["distance"] is not None else math.inf)
    return shown


def build_maps_url(origin_lat, origin_lng, item: dict) -> str:
    """建立 Google Maps 外部導航或搜尋連結。"""
    lat, lng = item.get("lat"), item.get("lng")
    if lat is not None and lng is not None and lat != "" and lng != "":
        destination = f"{lat},{lng}"
    else:
        destination = str(item.get("address", "")).strip() or str(item.get("place", "")).strip()

    if origin_lat is not None and origin_lng is not None:
        return (
            "https://www.google.com/maps/dir/?api=1"
            f"&origin={quote_plus(f'{origin_lat},{origin_lng}')}"
            f"&destination={quote_plus(destination)}"
        )
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(destination)}"


def validate_join_frontend(item: dict, raw_name: str) -> str:
    """前端先檢查空白暱稱、額滿與重複報名（與 GAS 後端雙重把關）。"""
    clean_name = raw_name.strip()
    if not clean_name:
        raise ValueError("請填寫報名暱稱")
    if is_event_full(item):
        raise ValueError("此活動名額已滿，無法報名")

    normalized = clean_name.casefold()
    host_name = str(item.get("host", "")).strip().casefold()
    if host_name and host_name == normalized:
        raise ValueError("這個暱稱已報名（主揪也已占用一個名額）")

    joined_names = item.get("joined_names") or []
    if any(str(existing).strip().casefold() == normalized for existing in joined_names):
        raise ValueError("這個暱稱已報名（主揪也已占用一個名額）")

    if not URL:
        already_joined = any(
            row["eventId"] == item["id"] and row["name"].strip().casefold() == normalized
            for row in st.session_state.demo_joins
        )
        if already_joined:
            raise ValueError("這個暱稱已報名（主揪也已占用一個名額）")

    return clean_name


def submit_join(item: dict, raw_name: str) -> None:
    """執行報名流程：前端檢查後再送交雲端 GAS 或寫入示範資料。"""
    clean_name = validate_join_frontend(item, raw_name)
    is_demo_item = str(item.get("id", "")).startswith("D")
    if URL and not is_demo_item:
        gas_post({"action": "joinEvent", "eventId": item["id"], "name": clean_name})
        fetch_events.clear()
    else:
        target = next(row for row in st.session_state.demo_events if row["id"] == item["id"])
        target["joined"] += 1
        target.setdefault("joined_names", [target["host"]]).append(clean_name)
        st.session_state.demo_joins.append({"eventId": item["id"], "name": clean_name})


def show_flash_message() -> None:
    message = st.session_state.pop("success_message", None)
    if message:
        st.success(message)


init_session_state()

st.title("🎓 校園生活揪團趣")
st.caption("支援瀏覽器定位、OpenStreetMap 地圖選點、直線距離計算，以及關鍵字搜尋與額滿過濾。")
if URL:
    st.info("☁️ GAS 試算表雲端資料模式（即時同步 Google 試算表）")
else:
    st.warning("🧪 本機示範模式（未設定 GAS_WEB_APP_URL，資料僅暫存於目前瀏覽器執行記憶體）")
show_flash_message()

with st.sidebar:
    st.header("📍 我的出發位置")
    mode = st.radio("選擇出發位置", ["瀏覽器目前位置", "手動輸入座標"])
    origin_lat = origin_lng = None
    if mode == "瀏覽器目前位置":
        position = streamlit_geolocation()
        if position and position.get("latitude") is not None and position.get("longitude") is not None:
            st.session_state.origin_lat = float(position["latitude"])
            st.session_state.origin_lng = float(position["longitude"])
        origin_lat, origin_lng = st.session_state.origin_lat, st.session_state.origin_lng
        if origin_lat is not None:
            st.success(f"已取得目前位置：{origin_lat:.5f}, {origin_lng:.5f}")
        else:
            st.caption("點擊定位按鈕並允許瀏覽器存取位置；若無法定位可改用手動輸入座標。")
    else:
        origin_lat = st.number_input("緯度", min_value=-90.0, max_value=90.0, value=MAP_START[0], format="%.5f")
        origin_lng = st.number_input("經度", min_value=-180.0, max_value=180.0, value=MAP_START[1], format="%.5f")

    st.divider()
    st.header("🎯 條件篩選")
    category_filter = st.selectbox("活動類別", ["全部", *CATEGORIES])
    max_km = st.slider("距離範圍（直線）公里", 1, 50, 20)
    include_unknown = st.checkbox("顯示無法計算距離的活動", value=True)
    st.caption("無法計算距離時，可能是尚未允許定位或活動缺少座標。出發位置不會寫入試算表。")

left, right = st.columns([1.4, 1])

with left:
    st.header("📋 活動清單")
    search_col, filter_col = st.columns([2, 1.2])
    with search_col:
        search_keyword = st.text_input(
            "活動名稱／地標關鍵字搜尋",
            placeholder="輸入關鍵字（例如：聚餐、排球、演唱會）",
        )
    with filter_col:
        st.write("")
        st.write("")
        hide_full = st.checkbox("隱藏已額滿活動", value=False)

    try:
        events = get_events()
    except Exception as exc:
        st.error(f"讀取失敗：{exc}")
        events = []

    shown = filter_events(
        events=events,
        origin_lat=origin_lat,
        origin_lng=origin_lng,
        category_filter=category_filter,
        max_km=max_km,
        include_unknown=include_unknown,
        keyword=search_keyword,
        hide_full=hide_full,
    )

    if not shown:
        st.info("目前範圍或搜尋條件內沒有符合的活動。")

    for item in shown:
        full = is_event_full(item)
        with st.container(border=True):
            status_badge = "🔴 已額滿" if full else "🟢 可報名"
            st.subheader(f"{item.get('title', '未命名活動')}（{status_badge}）")
            st.write(f"🏷️ {item.get('category', '')}｜🕒 {item.get('date', '')} {item.get('time', '')}")
            st.write(f"📍 {item.get('place', '')}｜{item.get('address', '')}")
            st.write(f"👤 主揪：{item.get('host', '')} 👥 名額：{item.get('joined', 0)} / {item.get('capacity', 0)}")
            dist = item.get("distance")
            st.metric("直線距離", f"{dist:.1f} 公里" if dist is not None else "尚無座標或尚未定位")

            with st.form(f"join_{item.get('id')}"):
                name = st.text_input("報名暱稱", key=f"name_{item.get('id')}")
                join = st.form_submit_button("我要報名")
            if join:
                try:
                    submit_join(item, name)
                    st.session_state.success_message = "報名完成！"
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

            st.link_button("🧭 開啟 Google Maps 導航", build_maps_url(origin_lat, origin_lng, item))

with right:
    st.header("🗺️ 在地圖選活動地點")
    st.caption("地圖預設為臺大／公館生活圈；請先點擊地圖選取地點取得座標，再填表建立活動。地圖來源：© OpenStreetMap contributors。")

    map_obj = folium.Map(
        location=st.session_state.map_center,
        zoom_start=st.session_state.map_zoom,
        tiles="OpenStreetMap",
        control_scale=True,
    )
    if st.session_state.picked:
        selected = [float(st.session_state.pick_lat), float(st.session_state.pick_lng)]
        folium.Marker(selected, tooltip="目前選取的活動位置").add_to(map_obj)

    map_key = f"place_picker_{st.session_state.map_key_id}"
    result = st_folium(
        map_obj,
        height=330,
        width=None,
        key=map_key,
        returned_objects=["last_clicked", "bounds", "zoom"],
    )
    if result:
        bounds = result.get("bounds") or {}
        southwest, northeast = bounds.get("_southWest"), bounds.get("_northEast")
        if southwest and northeast:
            try:
                st.session_state.map_center = [
                    (float(southwest["lat"]) + float(northeast["lat"])) / 2,
                    (float(southwest["lng"]) + float(northeast["lng"])) / 2,
                ]
            except (KeyError, TypeError, ValueError):
                pass
        zoom = result.get("zoom")
        if isinstance(zoom, (int, float)):
            st.session_state.map_zoom = int(zoom)
        click = result.get("last_clicked")
        if click and click.get("lat") is not None and click.get("lng") is not None:
            new_click = (round(float(click["lat"]), 7), round(float(click["lng"]), 7))
            if new_click != st.session_state.handled_click:
                st.session_state.handled_click = new_click
                st.session_state.pick_lat, st.session_state.pick_lng = new_click
                st.session_state.picked = True
                try:
                    suggested_place, suggested_address = reverse_geocode_osm(new_click[0], new_click[1])
                    if suggested_place:
                        st.session_state.place = suggested_place
                    if suggested_address:
                        st.session_state.address = suggested_address
                    st.session_state.geocode_status = (
                        "ok",
                        "已自動帶入地標與地址建議，可自由修改（圖資來源：© OpenStreetMap Nominatim）。",
                    )
                except Exception:
                    st.session_state.geocode_status = (
                        "warn",
                        "座標已選取，但地標自動查詢暫時無法連線，請手動輸入地標與地址。",
                    )
                st.rerun()

    if st.session_state.picked:
        st.success(f"已選位置：{st.session_state.pick_lat:.5f}, {st.session_state.pick_lng:.5f}")
        geo_status = st.session_state.get("geocode_status")
        if geo_status and geo_status[0] == "ok":
            st.caption(geo_status[1])
        elif geo_status and geo_status[0] == "warn":
            st.info(geo_status[1])
    else:
        st.warning("尚未選擇地點。請先在地圖上點選位置，再建立活動。")

    with st.form("create_event"):
        title = st.text_input("活動名稱")
        category = st.selectbox("類別", CATEGORIES)
        event_date = st.date_input("日期", value=date.today())
        event_time = st.time_input("時間", value=time(18, 0))
        place = st.text_input("地標/店家名稱", key="place")
        address = st.text_input("地址或補充說明", key="address")

        st.caption("手動輸入座標（選填：若不方便在地圖點選，可直接填寫緯度與經度）")
        lat_col, lng_col = st.columns(2)
        with lat_col:
            manual_lat = st.text_input("手動緯度")
        with lng_col:
            manual_lng = st.text_input("手動經度")

        host = st.text_input("主揪暱稱")
        capacity = st.number_input("名額（含主揪）", min_value=2, max_value=500, value=5)
        submit = st.form_submit_button("建立活動", type="primary")

    if submit:
        raw_lat = manual_lat.strip()
        raw_lng = manual_lng.strip()
        final_lat = None
        final_lng = None
        coord_error = None

        if raw_lat or raw_lng:
            if not (raw_lat and raw_lng):
                coord_error = "手動輸入座標時，緯度與經度必須同時填寫。"
            else:
                try:
                    parsed_lat = float(raw_lat)
                    parsed_lng = float(raw_lng)
                    if not (-90.0 <= parsed_lat <= 90.0 and -180.0 <= parsed_lng <= 180.0):
                        coord_error = "經緯度超出合理範圍（緯度 -90~90，經度 -180~180）。"
                    else:
                        final_lat = parsed_lat
                        final_lng = parsed_lng
                except ValueError:
                    coord_error = "手動輸入的經緯度格式不正確，請輸入數字。"
        elif st.session_state.picked:
            final_lat = float(st.session_state.pick_lat)
            final_lng = float(st.session_state.pick_lng)
        else:
            coord_error = "請先在地圖上點選位置，或手動輸入緯度與經度。"

        if coord_error:
            st.error(coord_error)
        elif not all([title.strip(), place.strip(), address.strip(), host.strip()]):
            st.warning("請完整填寫活動名稱、地標、地址與主揪暱稱。")
        else:
            payload = {
                "action": "createEvent",
                "title": title.strip(),
                "category": category,
                "date": event_date.isoformat(),
                "time": event_time.strftime("%H:%M"),
                "place": place.strip(),
                "address": address.strip(),
                "capacity": int(capacity),
                "host": host.strip(),
                "lat": final_lat,
                "lng": final_lng,
            }
            try:
                if URL:
                    gas_post(payload)
                    fetch_events.clear()
                else:
                    event_id = f"D{len(st.session_state.demo_events) + 1:03}"
                    st.session_state.demo_events.append(
                        {**payload, "id": event_id, "joined": 1, "joined_names": [host.strip()]}
                    )
                    st.session_state.demo_joins.append({"eventId": event_id, "name": host.strip()})
                st.session_state.picked = False
                st.session_state.handled_click = None
                st.session_state.clear_location_fields = True
                st.session_state.map_key_id += 1
                st.session_state.success_message = "活動已建立！若要再開一團，請重新在地圖點選或輸入座標。"
                st.rerun()
            except Exception as exc:
                st.error(f"建立失敗：{exc}")

st.divider()
st.caption("距離為球面直線距離，並非實際步行或行車里程。地圖點選座標為活動公開資料；您的目前位置不會寫入 Google 試算表。")
