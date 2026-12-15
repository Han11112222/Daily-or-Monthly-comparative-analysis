import calendar
from io import BytesIO
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from openpyxl.styles import Alignment, Font, Border, Side, PatternFill


# ─────────────────────────────────────────────
# 단위/환산 상수
# ─────────────────────────────────────────────
MJ_PER_NM3 = 42.563          # MJ / Nm3
MJ_TO_GJ = 1.0 / 1000.0      # MJ → GJ

# 사업계획 컬럼명(내부 표준명)
PLAN_COL = "계획(사업계획제출_MJ)"

# ─────────────────────────────────────────────
# 연도별 월별 사업계획 기본값 (단위: GJ, 1월~12월 순서)
#  - 여기에 적힌 연도는 엑셀 파일 값보다 이 값을 우선 사용
#  - 매월 말 수정할 때는 화면의 입력표에서 바로 고치거나, 아래 숫자를 바꾸면 됨
# ─────────────────────────────────────────────
DEFAULT_PLAN_GJ = {
    2027: [
        7_391_831, 5_828_572, 4_737_075, 2_865_176, 2_227_489, 1_973_544,
        1_895_894, 1_769_616, 1_808_318, 2_550_521, 3_959_297, 6_623_907,
    ],  # 연간합계 43,631,240 GJ
}

# ─────────────────────────────────────────────
# 구글 스프레드시트 (raw data)
#  - '링크가 있는 모든 사용자 → 뷰어' 로 공유되어 있어야 CSV로 읽힘
#  - 시트 ID/탭(gid)이 바뀌면 아래 값만 바꾸거나 .streamlit/secrets.toml 에
#    SUPPLY_SHEET_ID, SUPPLY_SHEET_GID 로 넣어도 됨
# ─────────────────────────────────────────────
DEFAULT_SHEET_ID = "13HrIz6OytYDykXeXzXJ02I6XbaKin1YaKBoO2kBd6Bs"
DEFAULT_SHEET_GID = "0"


def _secret(key: str, default: str) -> str:
    try:
        return str(st.secrets.get(key, default))
    except Exception:
        return default


def mj_to_gj(x):
    try:
        return x * MJ_TO_GJ
    except Exception:
        return np.nan


def mj_to_m3(x):
    try:
        return x / MJ_PER_NM3
    except Exception:
        return np.nan


def _df_map(df: pd.DataFrame, func):
    """pandas 버전(applymap → map) 호환용"""
    if hasattr(df, "map"):
        return df.map(func)
    return df.applymap(func)


# ─────────────────────────────────────────────
# 기본 설정
# ─────────────────────────────────────────────
st.set_page_config(
    page_title="도시가스 공급량: 일/월 기온 기반 예측력 비교",
    layout="wide",
)


# ─────────────────────────────────────────────
# 데이터 불러오기
# ─────────────────────────────────────────────
def _to_num(s: pd.Series) -> pd.Series:
    """'1,234' 같은 문자열/빈칸까지 안전하게 숫자로 변환"""
    return pd.to_numeric(s.astype(str).str.replace(",", "", regex=False).str.strip(), errors="coerce")


def _prepare_daily(df_raw: pd.DataFrame):
    need = ["일자", "공급량(MJ)", "공급량(M3)", "평균기온(℃)"]
    df_raw = df_raw[need].copy()
    df_raw["일자"] = pd.to_datetime(df_raw["일자"], errors="coerce")
    df_raw = df_raw.dropna(subset=["일자"]).copy()

    for c in ["공급량(MJ)", "공급량(M3)", "평균기온(℃)"]:
        df_raw[c] = _to_num(df_raw[c])

    # 같은 날짜가 중복되면 마지막 값 사용
    df_raw = df_raw.drop_duplicates(subset=["일자"], keep="last").sort_values("일자")

    df_raw["연도"] = df_raw["일자"].dt.year
    df_raw["월"] = df_raw["일자"].dt.month
    df_raw["일"] = df_raw["일자"].dt.day

    df_temp_all = df_raw.dropna(subset=["평균기온(℃)"]).copy()
    df_model = df_temp_all.dropna(subset=["공급량(MJ)"]).copy()
    return df_model, df_temp_all


@st.cache_data(ttl=600, show_spinner="구글 시트에서 일일실적 불러오는 중...")
def load_daily_data():
    """
    1순위: 구글 스프레드시트(CSV export)  → 10분 캐시
    2순위: 같은 폴더의 '공급량(일일실적).xlsx' (시트 접속 실패 시 비상용)
    반환: (공급량 있는 데이터, 기온 있는 전체 데이터, 데이터 출처 문구)
    """
    sheet_id = _secret("SUPPLY_SHEET_ID", DEFAULT_SHEET_ID)
    gid = _secret("SUPPLY_SHEET_GID", DEFAULT_SHEET_GID)
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"

    need = ["일자", "공급량(MJ)", "공급량(M3)", "평균기온(℃)"]
    try:
        df_raw = pd.read_csv(url, usecols=need)
        df_model, df_temp_all = _prepare_daily(df_raw)
        if df_model.empty:
            raise ValueError("시트에서 공급량 데이터를 읽지 못함")
        return df_model, df_temp_all, "구글 스프레드시트"
    except Exception as e:
        excel_path = Path(__file__).parent / "공급량(일일실적).xlsx"
        if excel_path.exists():
            df_model, df_temp_all = _prepare_daily(pd.read_excel(excel_path))
            return df_model, df_temp_all, f"로컬 엑셀(시트 접속 실패: {type(e).__name__})"
        raise


@st.cache_data
def load_corr_data() -> pd.DataFrame | None:
    excel_path = Path(__file__).parent / "상관도분석.xlsx"
    if not excel_path.exists():
        return None
    return pd.read_excel(excel_path)


@st.cache_data
def load_monthly_plan() -> pd.DataFrame:
    """
    사업계획(월별) 엑셀. 파일/시트가 없거나 해당 연도가 없어도 앱이 죽지 않도록
    빈 표를 돌려주고, 화면에서 직접 입력할 수 있게 함.
    반환 컬럼: 연, 월, PLAN_COL(MJ)
    """
    excel_path = Path(__file__).parent / "공급량(계획_실적).xlsx"
    empty = pd.DataFrame({"연": pd.Series(dtype=int), "월": pd.Series(dtype=int), PLAN_COL: pd.Series(dtype=float)})
    if not excel_path.exists():
        return empty
    try:
        df = pd.read_excel(excel_path, sheet_name="월별계획_실적")
    except Exception:
        return empty

    df["연"] = df["연"].astype(int)
    df["월"] = df["월"].astype(int)
    plan_col = _find_plan_col(df)
    if plan_col not in df.columns:
        return empty
    out = df[["연", "월", plan_col]].rename(columns={plan_col: PLAN_COL}).copy()
    out[PLAN_COL] = pd.to_numeric(out[PLAN_COL], errors="coerce")
    return out


@st.cache_data
def load_effective_calendar() -> pd.DataFrame | None:
    """
    공휴일/명절 달력.
    - effective_days_calendar.xlsx 에 있는 연도는 그대로 사용
    - 엑셀에 없는 연도(예: 2027)는 'holidays' 패키지가 설치돼 있으면 자동 보충
      (pip install holidays)
    """
    frames = []
    covered_years = set()

    excel_path = Path(__file__).parent / "effective_days_calendar.xlsx"
    if excel_path.exists():
        df = pd.read_excel(excel_path)
        if "날짜" in df.columns:
            df["일자"] = pd.to_datetime(df["날짜"].astype(str), format="%Y%m%d", errors="coerce")
            for col in ["공휴일여부", "명절여부"]:
                if col not in df.columns:
                    df[col] = False
            df["공휴일여부"] = df["공휴일여부"].fillna(False).astype(bool)
            df["명절여부"] = df["명절여부"].fillna(False).astype(bool)
            df = df.dropna(subset=["일자"])
            frames.append(df[["일자", "공휴일여부", "명절여부"]].copy())
            covered_years = set(df["일자"].dt.year.astype(int).unique().tolist())

    # 엑셀에 없는 연도 보충
    try:
        import holidays  # type: ignore

        need_years = [y for y in range(2000, 2036) if y not in covered_years]
        rows = []
        for y in need_years:
            kr = holidays.country_holidays("KR", years=y)
            for d, name in kr.items():
                nm = str(name)
                is_fest = any(k in nm for k in ["설날", "추석", "Korean New Year", "Chuseok", "Seollal"])
                rows.append({"일자": pd.Timestamp(d), "공휴일여부": True, "명절여부": is_fest})
        if rows:
            frames.append(pd.DataFrame(rows))
    except Exception:
        pass

    if not frames:
        return None

    cal = pd.concat(frames, ignore_index=True)
    cal = cal.groupby("일자", as_index=False)[["공휴일여부", "명절여부"]].max()
    return cal


def _calendar_covers_year(year: int) -> bool:
    cal = load_effective_calendar()
    if cal is None or cal.empty:
        return False
    return bool((cal["일자"].dt.year == year).any())


def _attach_calendar(df: pd.DataFrame) -> pd.DataFrame:
    """일자 기준으로 공휴일여부/명절여부 컬럼을 붙임 (없으면 False)"""
    out = df.copy()
    cal = load_effective_calendar()
    if cal is not None and not cal.empty:
        out = out.merge(cal, on="일자", how="left")
    for c in ["공휴일여부", "명절여부"]:
        if c not in out.columns:
            out[c] = False
        out[c] = out[c].fillna(False).astype(bool)
    return out


# ─────────────────────────────────────────────
# 유틸 함수들
# ─────────────────────────────────────────────
def fit_poly3_and_r2(x: pd.Series, y: pd.Series):
    x = np.asarray(x, dtype="float64")
    y = np.asarray(y, dtype="float64")
    if len(x) < 4:
        return None, None, None

    coef = np.polyfit(x, y, 3)
    y_pred = np.polyval(coef, x)

    ss_res = np.sum((y - y_pred) ** 2)
    ss_tot = np.sum((y - np.mean(y)) ** 2)

    r2 = np.nan if ss_tot == 0 else 1 - ss_res / ss_tot
    return coef, y_pred, r2


def plot_poly_fit(x, y, coef, title, x_label, y_label):
    x = np.asarray(x, dtype="float64")
    y = np.asarray(y, dtype="float64")

    x_grid = np.linspace(x.min(), x.max(), 200)
    y_grid = np.polyval(coef, x_grid)

    fig = go.Figure()
    fig.add_trace(go.Scatter(x=x, y=y, mode="markers", name="실적"))
    fig.add_trace(go.Scatter(x=x_grid, y=y_grid, mode="lines", name="3차 다항식 예측"))
    fig.update_layout(
        title=title,
        xaxis_title=x_label,
        yaxis_title=y_label,
        margin=dict(l=20, r=20, t=40, b=20),
    )
    return fig


def format_table_generic(df, percent_cols=None, temp_cols=None):
    df = df.copy()
    percent_cols = percent_cols or []
    temp_cols = temp_cols or []

    def _fmt_no_comma(x):
        if pd.isna(x):
            return ""
        try:
            return f"{int(x)}"
        except Exception:
            return str(x)

    for col in df.columns:
        if df[col].dtype == bool:
            df[col] = df[col].map(lambda x: "공휴일" if x else "")
            continue

        if col in percent_cols:
            df[col] = df[col].map(lambda x: f"{x:.4f}" if pd.notna(x) else "")
        elif col in temp_cols:
            df[col] = df[col].map(lambda x: f"{x:.2f}" if pd.notna(x) else "")
        elif pd.api.types.is_numeric_dtype(df[col]):
            if col in ["연", "연도", "월", "일"]:
                df[col] = df[col].map(_fmt_no_comma)
            else:
                df[col] = df[col].map(lambda x: f"{x:,.0f}" if pd.notna(x) else "")
    return df


def show_table_no_index(df: pd.DataFrame, height: int = 260):
    df_to_show = df.copy()
    try:
        st.dataframe(df_to_show, use_container_width=True, hide_index=True, height=height)
        return
    except TypeError:
        pass

    try:
        st.table(df_to_show.style.hide(axis="index"))
        return
    except Exception:
        pass

    st.table(df_to_show)


def _format_excel_sheet(ws, freeze="A2", center=True, width_map=None):
    if freeze:
        ws.freeze_panes = freeze

    if center:
        for row in ws.iter_rows(min_row=1, max_row=ws.max_row, min_col=1, max_col=ws.max_column):
            for c in row:
                c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    if width_map:
        for col_letter, w in width_map.items():
            ws.column_dimensions[col_letter].width = w


def _find_plan_col(df_plan: pd.DataFrame) -> str:
    candidates = [
        PLAN_COL,
        "계획(사업계획제출)",
        "계획_MJ",
        "계획",
    ]
    for c in candidates:
        if c in df_plan.columns:
            return c
    nums = [c for c in df_plan.columns if pd.api.types.is_numeric_dtype(df_plan[c]) and c not in ("연", "월")]
    return nums[0] if nums else PLAN_COL


def make_month_plan_horizontal(df_plan: pd.DataFrame, target_year: int, plan_col: str) -> pd.DataFrame:
    df_year = df_plan[df_plan["연"] == target_year][["월", plan_col]].copy()
    base = pd.DataFrame({"월": list(range(1, 13))})
    df_year = base.merge(df_year, on="월", how="left")

    df_year = df_year.rename(columns={plan_col: "월별 계획(MJ)"})
    total_mj = df_year["월별 계획(MJ)"].sum(skipna=True)

    df_year["월별 계획(GJ)"] = (df_year["월별 계획(MJ)"].apply(mj_to_gj)).round(0)
    df_year["월별 계획(㎥)"] = (df_year["월별 계획(MJ)"].apply(mj_to_m3)).round(0)

    total_gj = mj_to_gj(total_mj)
    total_m3 = mj_to_m3(total_mj)

    row_gj = {}
    row_m3 = {}
    for m in range(1, 13):
        v_gj = df_year.loc[df_year["월"] == m, "월별 계획(GJ)"].iloc[0]
        v_m3 = df_year.loc[df_year["월"] == m, "월별 계획(㎥)"].iloc[0]
        row_gj[f"{m}월"] = v_gj
        row_m3[f"{m}월"] = v_m3

    row_gj["연간합계"] = round(total_gj, 0) if pd.notna(total_gj) else np.nan
    row_m3["연간합계"] = round(total_m3, 0) if pd.notna(total_m3) else np.nan

    out = pd.DataFrame([row_gj, row_m3])
    out.insert(0, "구분", ["사업계획(월별 계획, GJ)", "사업계획(월별 계획, ㎥)"])
    return out


# ─────────────────────────────────────────────
# 엑셀: 누적계획현황 시트 추가(요청사항)
# ─────────────────────────────────────────────
def _add_cumulative_status_sheet(wb, annual_year: int):
    """
    마지막 시트에 '누적계획현황'을 추가.
    - B1 기준일 입력 → 일/월/연 목표·누적(GJ, m³) + 진행률 자동 계산
    - 데이터는 '연간' 시트의 일자(D열), 예상공급량(GJ)=O열, 예상공급량(m³)=P열을 참조
    """
    sheet_name = "누적계획현황"
    if sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        return

    ws = wb.create_sheet(sheet_name)

    thin = Side(style="thin", color="999999")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_fill = PatternFill("solid", fgColor="F2F2F2")

    ws["A1"] = "기준일"
    ws["A1"].font = Font(bold=True)
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")

    ws["B1"] = pd.Timestamp(f"{annual_year}-01-01").to_pydatetime()
    ws["B1"].number_format = "yyyy-mm-dd"
    ws["B1"].alignment = Alignment(horizontal="center", vertical="center")
    ws["B1"].font = Font(bold=True)

    headers = ["구분", "목표(GJ)", "누적(GJ)", "목표(m³)", "누적(m³)", "진행률(GJ)"]
    start_row = 3
    for j, h in enumerate(headers, start=1):
        c = ws.cell(row=start_row, column=j, value=h)
        c.font = Font(bold=True)
        c.fill = header_fill
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = border

    rows = [("일", 4), ("월", 5), ("연", 6)]
    for label, r in rows:
        ws.cell(row=r, column=1, value=label).alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(row=r, column=1).border = border

    d = "$B$1"

    ws["B4"] = f'=IFERROR(XLOOKUP({d},연간!$D:$D,연간!$O:$O),"")'
    ws["C4"] = "=B4"
    ws["D4"] = f'=IFERROR(XLOOKUP({d},연간!$D:$D,연간!$P:$P),"")'
    ws["E4"] = "=D4"
    ws["F4"] = '=IFERROR(IF(B4=0,"",C4/B4),"")'

    ws["B5"] = f'=SUMIFS(연간!$O:$O,연간!$A:$A,YEAR({d}),연간!$B:$B,MONTH({d}))'
    ws["C5"] = f'=SUMIFS(연간!$O:$O,연간!$D:$D,">="&EOMONTH({d},-1)+1,연간!$D:$D,"<="&{d})'
    ws["D5"] = f'=SUMIFS(연간!$P:$P,연간!$A:$A,YEAR({d}),연간!$B:$B,MONTH({d}))'
    ws["E5"] = f'=SUMIFS(연간!$P:$P,연간!$D:$D,">="&EOMONTH({d},-1)+1,연간!$D:$D,"<="&{d})'
    ws["F5"] = '=IFERROR(IF(B5=0,"",C5/B5),"")'

    ws["B6"] = f'=SUMIFS(연간!$O:$O,연간!$A:$A,YEAR({d}))'
    ws["C6"] = f'=SUMIFS(연간!$O:$O,연간!$D:$D,">="&DATE(YEAR({d}),1,1),연간!$D:$D,"<="&{d})'
    ws["D6"] = f'=SUMIFS(연간!$P:$P,연간!$A:$A,YEAR({d}))'
    ws["E6"] = f'=SUMIFS(연간!$P:$P,연간!$D:$D,">="&DATE(YEAR({d}),1,1),연간!$D:$D,"<="&{d})'
    ws["F6"] = '=IFERROR(IF(B6=0,"",C6/B6),"")'

    for r in range(4, 7):
        for c in range(2, 6):  # B~E
            cell = ws.cell(row=r, column=c)
            cell.number_format = "#,##0"
            cell.alignment = Alignment(horizontal="center", vertical="center")
            cell.border = border

        pct = ws.cell(row=r, column=6)  # F
        pct.number_format = "0.00%"
        pct.alignment = Alignment(horizontal="center", vertical="center")
        pct.border = border

    for r in range(start_row, 7):
        ws.cell(row=r, column=1).border = border
        ws.cell(row=r, column=1).alignment = Alignment(horizontal="center", vertical="center")

    ws.column_dimensions["A"].width = 10
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 16
    ws.column_dimensions["D"].width = 16
    ws.column_dimensions["E"].width = 16
    ws.column_dimensions["F"].width = 14

    ws.freeze_panes = "A4"


# ─────────────────────────────────────────────
# Daily 공급량 분석용 함수
# ─────────────────────────────────────────────
RESULT_COLS = [
    "연",
    "월",
    "일",
    "일자",
    "요일",
    "weekday_idx",
    "nth_dow",
    "구분",
    "공휴일여부",
    "최근N년_평균공급량(MJ)",
    "최근N년_총공급량(MJ)",
    "일별비율",
    "예상공급량(MJ)",
]


def _pick_complete_years(df_daily: pd.DataFrame, target_year: int, target_month: int, n_years: int):
    """
    대상연도 이전 연도 중, 대상월의 '일수가 전부 채워진' 연도만 골라
    가장 최근 n_years 개를 반환.
    (예: 2026년 12월은 14일까지만 있으므로 2027년 12월 계산에서 제외되고,
         그만큼 더 과거 연도로 채워서 항상 n_years 개를 확보)
    반환: (사용연도 리스트(오름차순), 일부만 있어 제외된 연도 리스트)
    """
    df_m = df_daily[(df_daily["연도"] < target_year) & (df_daily["월"] == target_month)]
    df_m = df_m.dropna(subset=["공급량(MJ)"])
    cnt = df_m.groupby("연도")["일"].nunique()

    complete, partial = [], []
    for y, c in cnt.items():
        if c == calendar.monthrange(int(y), target_month)[1]:
            complete.append(int(y))
        else:
            partial.append(int(y))

    complete = sorted(complete, reverse=True)[:n_years]
    # 사용 구간보다 최근에 있는 불완전 연도만 안내용으로 남김
    if complete:
        partial = [y for y in partial if y > min(complete)]
    return sorted(complete), sorted(partial)


def _allocate_daily_mj(ratio: pd.Series, plan_total_mj: float) -> pd.Series:
    """
    월 계획(MJ)을 일별비율로 나누되 GJ 정수 단위로 배분하고,
    그 달 '마지막 일자'에 나머지를 몰아서 월 합계(GJ)가 계획과 정확히 일치하게 함.
    (입력 ratio 는 일자 오름차순이어야 함. 반환은 MJ = GJ × 1000)
    """
    if pd.isna(plan_total_mj):
        return pd.Series(np.nan, index=ratio.index)

    plan_gj = float(round(plan_total_mj * MJ_TO_GJ))
    daily_gj = (ratio * plan_gj).round(0)
    daily_gj.iloc[-1] = plan_gj - daily_gj.iloc[:-1].sum()
    return daily_gj / MJ_TO_GJ


def make_daily_plan_table(
    df_daily: pd.DataFrame,
    df_plan: pd.DataFrame,
    target_year: int = 2027,
    target_month: int = 1,
    recent_window: int = 3,
) -> tuple[pd.DataFrame | None, pd.DataFrame | None, list[int], pd.DataFrame]:
    plan_col = _find_plan_col(df_plan)

    used_years, _partial = _pick_complete_years(df_daily, target_year, target_month, recent_window)
    if len(used_years) == 0:
        return None, None, [], pd.DataFrame()

    df_recent = df_daily[(df_daily["연도"].isin(used_years)) & (df_daily["월"] == target_month)].copy()
    df_recent = df_recent.dropna(subset=["공급량(MJ)"])
    if df_recent.empty:
        return None, None, used_years, pd.DataFrame()

    # ── 1) 과거 데이터: 요일/공휴일 구분, 그 달 대비 일별 비율 ──
    df_recent = df_recent.sort_values(["연도", "일"]).copy()
    df_recent["weekday_idx"] = df_recent["일자"].dt.weekday  # 0=월, 6=일

    df_recent = _attach_calendar(df_recent)
    df_recent["is_holiday"] = df_recent["공휴일여부"] | df_recent["명절여부"]

    df_recent["is_weekend"] = (df_recent["weekday_idx"] >= 5) | df_recent["is_holiday"]
    df_recent["is_weekday1"] = (~df_recent["is_weekend"]) & (df_recent["weekday_idx"].isin([0, 4]))  # 월,금
    df_recent["is_weekday2"] = (~df_recent["is_weekend"]) & (df_recent["weekday_idx"].isin([1, 2, 3]))  # 화수목

    df_recent["month_total"] = df_recent.groupby("연도")["공급량(MJ)"].transform("sum")
    df_recent["ratio"] = df_recent["공급량(MJ)"] / df_recent["month_total"]

    # 그 달의 n번째 해당 요일 (1째 월요일, 2째 월요일 ...)
    df_recent["nth_dow"] = (
        df_recent.sort_values(["연도", "일"])
        .groupby(["연도", "weekday_idx"])
        .cumcount()
        + 1
    )

    weekend_mask = df_recent["is_weekend"]
    w1_mask = df_recent["is_weekday1"]
    w2_mask = df_recent["is_weekday2"]

    def _grp(mask, keys):
        sub = df_recent[mask]
        return sub.groupby(keys)["ratio"].mean().to_dict() if len(sub) > 0 else {}

    ratio_weekend_group_dict = _grp(weekend_mask, ["weekday_idx", "nth_dow"])
    ratio_weekend_by_dow_dict = _grp(weekend_mask, "weekday_idx")
    ratio_w1_group_dict = _grp(w1_mask, ["weekday_idx", "nth_dow"])
    ratio_w1_by_dow_dict = _grp(w1_mask, "weekday_idx")
    ratio_w2_group_dict = _grp(w2_mask, ["weekday_idx", "nth_dow"])
    ratio_w2_by_dow_dict = _grp(w2_mask, "weekday_idx")

    # ── 2) 대상월(예: 2027-01): 같은 방식으로 요일/공휴일/n번째 요일 구분 ──
    last_day = calendar.monthrange(target_year, target_month)[1]
    date_range = pd.date_range(f"{target_year}-{target_month:02d}-01", periods=last_day, freq="D")

    df_target = pd.DataFrame({"일자": date_range})
    df_target["연"] = target_year
    df_target["월"] = target_month
    df_target["일"] = df_target["일자"].dt.day
    df_target["weekday_idx"] = df_target["일자"].dt.weekday

    df_target = _attach_calendar(df_target)

    df_target["is_holiday"] = df_target["공휴일여부"] | df_target["명절여부"]
    df_target["is_weekend"] = (df_target["weekday_idx"] >= 5) | df_target["is_holiday"]
    df_target["is_weekday1"] = (~df_target["is_weekend"]) & (df_target["weekday_idx"].isin([0, 4]))
    df_target["is_weekday2"] = (~df_target["is_weekend"]) & (df_target["weekday_idx"].isin([1, 2, 3]))

    weekday_names = ["월", "화", "수", "목", "금", "토", "일"]
    df_target["요일"] = df_target["weekday_idx"].map(lambda i: weekday_names[i])

    df_target["nth_dow"] = df_target.sort_values("일").groupby("weekday_idx").cumcount() + 1

    def _label(row):
        if row["is_weekend"]:
            return "주말/공휴일"
        if row["is_weekday1"]:
            return "평일1(월·금)"
        return "평일2(화·수·목)"

    df_target["구분"] = df_target.apply(_label, axis=1)

    def _pick_ratio(row):
        dow = int(row["weekday_idx"])
        nth = int(row["nth_dow"])
        key = (dow, nth)

        if bool(row["is_weekend"]):
            v = ratio_weekend_group_dict.get(key, None)
            if v is None or pd.isna(v):
                v = ratio_weekend_by_dow_dict.get(dow, None)
            return v

        if bool(row["is_weekday1"]):
            v = ratio_w1_group_dict.get(key, None)
            if v is None or pd.isna(v):
                v = ratio_w1_by_dow_dict.get(dow, None)
            return v

        v = ratio_w2_group_dict.get(key, None)
        if v is None or pd.isna(v):
            v = ratio_w2_by_dow_dict.get(dow, None)
        return v

    df_target["raw"] = df_target.apply(_pick_ratio, axis=1).astype("float64")

    # 과거에 같은 케이스가 없던 날(예: 평일에 낀 공휴일)은 같은 구분의 평균으로 보정
    overall_mean = df_target["raw"].dropna().mean() if df_target["raw"].notna().any() else np.nan

    for cat in ["주말/공휴일", "평일1(월·금)", "평일2(화·수·목)"]:
        mask = df_target["구분"] == cat
        if mask.any():
            m = df_target.loc[mask, "raw"].dropna().mean()
            if pd.isna(m):
                m = overall_mean
            df_target.loc[mask, "raw"] = df_target.loc[mask, "raw"].fillna(m)

    if df_target["raw"].isna().all():
        df_target["raw"] = 1.0

    # ── 3) 일별비율 = raw / SUM(raw)  → 합계 100% ──
    raw_sum = df_target["raw"].sum()
    df_target["일별비율"] = (df_target["raw"] / raw_sum) if raw_sum > 0 else (1.0 / last_day)

    month_total_all = df_recent["공급량(MJ)"].sum()
    df_target["최근N년_총공급량(MJ)"] = df_target["일별비율"] * month_total_all
    df_target["최근N년_평균공급량(MJ)"] = df_target["최근N년_총공급량(MJ)"] / len(used_years)

    # ── 4) 월 사업계획 × 일별비율 = 일별 예상공급량 ──
    row_plan = df_plan[(df_plan["연"] == target_year) & (df_plan["월"] == target_month)]
    plan_total = float(row_plan[plan_col].iloc[0]) if (not row_plan.empty and pd.notna(row_plan[plan_col].iloc[0])) else np.nan

    df_target = df_target.sort_values("일").reset_index(drop=True)

    # GJ 정수로 배분하고, 마지막 일자에서 월 합계(GJ)를 계획과 딱 맞춤
    df_target["예상공급량(MJ)"] = _allocate_daily_mj(df_target["일별비율"], plan_total)

    df_result = df_target[RESULT_COLS].copy()

    df_mat = (
        df_recent.pivot_table(index="일", columns="연도", values="공급량(MJ)", aggfunc="sum")
        .sort_index()
        .sort_index(axis=1)
    )

    df_debug_target = df_target[
        ["일", "일자", "요일", "weekday_idx", "nth_dow", "공휴일여부", "명절여부", "is_weekend", "구분", "raw", "일별비율"]
    ].copy()

    return df_result, df_mat, used_years, df_debug_target


def _build_year_daily_plan(df_daily: pd.DataFrame, df_plan: pd.DataFrame, target_year: int, recent_window: int):
    plan_col = _find_plan_col(df_plan)

    all_rows = []
    month_summary_rows = []

    for m in range(1, 13):
        df_res, _, used_years, _debug = make_daily_plan_table(
            df_daily=df_daily,
            df_plan=df_plan,
            target_year=target_year,
            target_month=m,
            recent_window=recent_window,
        )

        row_plan = df_plan[(df_plan["연"] == target_year) & (df_plan["월"] == m)]
        plan_total_mj = float(row_plan[plan_col].iloc[0]) if (not row_plan.empty and pd.notna(row_plan[plan_col].iloc[0])) else np.nan

        if df_res is None:
            # 참고할 과거 실적이 전혀 없는 달 → 일수로 균등 배분
            last_day = calendar.monthrange(target_year, m)[1]
            dr = pd.date_range(f"{target_year}-{m:02d}-01", periods=last_day, freq="D")
            tmp = pd.DataFrame({"일자": dr})
            tmp["연"] = target_year
            tmp["월"] = m
            tmp["일"] = tmp["일자"].dt.day
            tmp["weekday_idx"] = tmp["일자"].dt.weekday
            weekday_names = ["월", "화", "수", "목", "금", "토", "일"]
            tmp["요일"] = tmp["weekday_idx"].map(lambda i: weekday_names[i])
            tmp["nth_dow"] = tmp.groupby("weekday_idx").cumcount() + 1

            tmp = _attach_calendar(tmp)

            tmp["is_holiday"] = tmp["공휴일여부"] | tmp["명절여부"]
            tmp["is_weekend"] = (tmp["weekday_idx"] >= 5) | tmp["is_holiday"]
            tmp["구분"] = np.where(
                tmp["is_weekend"], "주말/공휴일",
                np.where(tmp["weekday_idx"].isin([0, 4]), "평일1(월·금)", "평일2(화·수·목)")
            )

            tmp["일별비율"] = 1.0 / last_day if last_day > 0 else 0.0
            tmp["최근N년_총공급량(MJ)"] = np.nan
            tmp["최근N년_평균공급량(MJ)"] = np.nan
            tmp = tmp.sort_values("일").reset_index(drop=True)
            tmp["예상공급량(MJ)"] = _allocate_daily_mj(tmp["일별비율"], plan_total_mj)

            df_res = tmp[RESULT_COLS].copy()

        all_rows.append(df_res)

        month_summary_rows.append(
            {
                "월": m,
                "월간 계획(GJ)": round(mj_to_gj(plan_total_mj), 0) if pd.notna(plan_total_mj) else np.nan,
                "월간 계획(㎥)": round(mj_to_m3(plan_total_mj), 0) if pd.notna(plan_total_mj) else np.nan,
            }
        )

    df_year = pd.concat(all_rows, ignore_index=True)
    df_year = df_year.sort_values(["월", "일"]).reset_index(drop=True)

    df_year_out = df_year.copy()

    for base_col in ["최근N년_평균공급량(MJ)", "최근N년_총공급량(MJ)", "예상공급량(MJ)"]:
        gj_col = base_col.replace("(MJ)", "(GJ)")
        m3_col = base_col.replace("(MJ)", "(㎥)")
        df_year_out[gj_col] = df_year_out[base_col].apply(mj_to_gj).round(0)
        df_year_out[m3_col] = df_year_out[base_col].apply(mj_to_m3).round(0)

    df_year_out = df_year_out[
        [
            "연", "월", "일", "일자", "요일", "weekday_idx", "nth_dow", "구분", "공휴일여부",
            "최근N년_평균공급량(GJ)", "최근N년_평균공급량(㎥)",
            "최근N년_총공급량(GJ)", "최근N년_총공급량(㎥)",
            "일별비율",
            "예상공급량(GJ)", "예상공급량(㎥)",
        ]
    ].copy()

    total_row = {
        "연": "",
        "월": "",
        "일": "",
        "일자": "",
        "요일": "합계",
        "weekday_idx": "",
        "nth_dow": "",
        "구분": "",
        "공휴일여부": False,
        "최근N년_평균공급량(GJ)": df_year_out["최근N년_평균공급량(GJ)"].sum(skipna=True),
        "최근N년_평균공급량(㎥)": df_year_out["최근N년_평균공급량(㎥)"].sum(skipna=True),
        "최근N년_총공급량(GJ)": df_year_out["최근N년_총공급량(GJ)"].sum(skipna=True),
        "최근N년_총공급량(㎥)": df_year_out["최근N년_총공급량(㎥)"].sum(skipna=True),
        "일별비율": df_year_out["일별비율"].sum(skipna=True),
        "예상공급량(GJ)": df_year_out["예상공급량(GJ)"].sum(skipna=True),
        "예상공급량(㎥)": df_year_out["예상공급량(㎥)"].sum(skipna=True),
    }
    df_year_with_total = pd.concat([df_year_out, pd.DataFrame([total_row])], ignore_index=True)

    df_month_sum = pd.DataFrame(month_summary_rows).sort_values("월").reset_index(drop=True)
    df_month_sum_total = pd.DataFrame(
        [{
            "월": "연간합계",
            "월간 계획(GJ)": df_month_sum["월간 계획(GJ)"].sum(skipna=True),
            "월간 계획(㎥)": df_month_sum["월간 계획(㎥)"].sum(skipna=True),
        }]
    )
    df_month_sum = pd.concat([df_month_sum, df_month_sum_total], ignore_index=True)

    return df_year_with_total, df_month_sum


def _make_display_table_gj_m3(df_mj: pd.DataFrame) -> pd.DataFrame:
    df = df_mj.copy()

    for base_col in ["최근N년_평균공급량(MJ)", "최근N년_총공급량(MJ)", "예상공급량(MJ)"]:
        if base_col not in df.columns:
            continue
        gj_col = base_col.replace("(MJ)", "(GJ)")
        m3_col = base_col.replace("(MJ)", "(㎥)")
        df[gj_col] = df[base_col].apply(mj_to_gj).round(0)
        df[m3_col] = df[base_col].apply(mj_to_m3).round(0)

    keep_cols = [
        "연", "월", "일", "요일", "weekday_idx", "nth_dow", "구분", "공휴일여부",
        "최근N년_평균공급량(GJ)", "최근N년_평균공급량(㎥)",
        "최근N년_총공급량(GJ)", "최근N년_총공급량(㎥)",
        "일별비율",
        "예상공급량(GJ)", "예상공급량(㎥)",
    ]
    keep_cols = [c for c in keep_cols if c in df.columns]
    return df[keep_cols].copy()


# ─────────────────────────────────────────────
# 사업계획(월별) 입력/확인 — 엑셀에 없는 연도(예: 2027)는 화면에서 직접 입력/붙여넣기
# ─────────────────────────────────────────────
def _plan_input_for_year(df_plan_file: pd.DataFrame, target_year: int) -> pd.DataFrame:
    """
    엑셀 계획표에 해당 연도 값이 있으면 그 값으로 채워서 보여주고,
    없으면 빈 표를 보여줘서 직접 입력(또는 엑셀에서 12개 월 값을 복사해 붙여넣기)하게 함.
    반환: 해당 연도 12개월의 [연, 월, PLAN_COL(MJ)]
    """
    base = (
        df_plan_file[df_plan_file["연"] == target_year]
        .drop_duplicates(subset=["월"], keep="last")
        .set_index("월")[PLAN_COL]
    )

    init = pd.DataFrame({"월": list(range(1, 13))})
    if target_year in DEFAULT_PLAN_GJ and len(DEFAULT_PLAN_GJ[target_year]) == 12:
        init["월별 계획(GJ)"] = [float(v) for v in DEFAULT_PLAN_GJ[target_year]]
        src_text = "코드에 입력된 기본값"
    else:
        init["월별 계획(GJ)"] = init["월"].map(
            lambda m: mj_to_gj(base[m]) if (m in base.index and pd.notna(base[m])) else np.nan
        )
        src_text = "엑셀 파일 값" if init["월별 계획(GJ)"].notna().any() else "입력 필요"

    has_empty = bool(init["월별 계획(GJ)"].isna().any())

    with st.expander(f"📝 {target_year}년 월별 사업계획 입력/수정 (단위: GJ) — {src_text}", expanded=has_empty):
        st.caption(
            "엑셀에서 1~12월 값 12개를 복사해서 '월별 계획(GJ)' 열에 붙여넣으면 돼. "
            "여기서 수정한 값이 아래 일별 분배·다운로드에 그대로 사용돼. (새로고침하면 기본값으로 돌아가니, 영구 변경은 코드의 DEFAULT_PLAN_GJ 수정)"
        )
        edited = st.data_editor(
            init,
            hide_index=True,
            disabled=["월"],
            key=f"plan_editor_{target_year}",
            use_container_width=True,
            column_config={
                "월": st.column_config.NumberColumn("월", format="%d"),
                "월별 계획(GJ)": st.column_config.NumberColumn("월별 계획(GJ)", min_value=0, format="%.0f"),
            },
        )

    out = pd.DataFrame(
        {
            "연": int(target_year),
            "월": edited["월"].astype(int).values,
            PLAN_COL: pd.to_numeric(edited["월별 계획(GJ)"], errors="coerce").values / MJ_TO_GJ,
        }
    )
    return out


# ─────────────────────────────────────────────
# (추가) 기온 히트맵용 유틸
# ─────────────────────────────────────────────
def _normalize_temp_input(df_in: pd.DataFrame) -> pd.DataFrame | None:
    """
    업로드된 기온 파일을 최대한 자동으로 맞춰서
    ['일자','평균기온(℃)','연도','월','일'] 형태로 반환
    """
    df = df_in.copy()

    # 날짜 컬럼 찾기
    date_candidates = ["일자", "날짜", "DATE", "Date"]
    date_col = next((c for c in date_candidates if c in df.columns), None)
    if date_col is None:
        return None

    # 기온 컬럼 찾기
    temp_candidates = ["평균기온(℃)", "평균기온", "기온", "TAVG", "AvgTemp"]
    temp_col = next((c for c in temp_candidates if c in df.columns), None)
    if temp_col is None:
        # 숫자 컬럼 중 하나를 기온으로 가정(최후수단)
        num_cols = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
        if not num_cols:
            return None
        temp_col = num_cols[0]

    # 날짜 파싱(yyyy-mm-dd / yyyymmdd 모두 대응)
    s = df[date_col]
    if pd.api.types.is_datetime64_any_dtype(s):
        dt = pd.to_datetime(s)
    else:
        s2 = s.astype(str).str.strip()
        dt = pd.to_datetime(s2, errors="coerce")
        # yyyymmdd 보정
        if dt.isna().mean() > 0.5:
            dt = pd.to_datetime(s2, format="%Y%m%d", errors="coerce")

    out = pd.DataFrame({
        "일자": dt,
        "평균기온(℃)": pd.to_numeric(df[temp_col], errors="coerce")
    }).dropna(subset=["일자"]).copy()

    out["연도"] = out["일자"].dt.year
    out["월"] = out["일자"].dt.month
    out["일"] = out["일자"].dt.day
    return out


def _render_daily_temp_heatmap(df_temp_all: pd.DataFrame):
    st.subheader("🧊 G. 기온분석 — 일일 평균기온 히트맵")
    st.caption("기본은 공급량 데이터에 포함된 평균기온(℃)을 사용하고, 필요하면 별도 기온 파일(XLSX)도 업로드해서 볼 수 있어.")

    up = st.file_uploader(
        "일일기온 파일 업로드(XLSX) (선택)",
        type=["xlsx"],
        key="temp_heatmap_uploader",
        help="권장 컬럼 예시: [일자] / [평균기온(℃)] (또는 날짜/기온 계열 유사 컬럼)",
    )

    df_temp_src = df_temp_all.copy()
    if up is not None:
        try:
            tmp = pd.read_excel(up)
            norm = _normalize_temp_input(tmp)
            if norm is None or norm.empty:
                st.warning("업로드 파일에서 날짜/기온 컬럼을 찾지 못해서 기본 기온 데이터로 표시할게.")
            else:
                df_temp_src = norm
        except Exception:
            st.warning("업로드 파일을 읽는 중 오류가 있어서 기본 기온 데이터로 표시할게.")

    if df_temp_src.empty:
        st.caption("표시할 기온 데이터가 없어.")
        return

    min_y = int(df_temp_src["연도"].min())
    max_y = int(df_temp_src["연도"].max())

    col1, col2 = st.columns([2, 1])
    with col1:
        y0, y1 = st.slider(
            "연도 범위",
            min_value=min_y,
            max_value=max_y,
            value=(max(min_y, max_y - 9), max_y),
            step=1,
            key="temp_year_slider",
        )
    with col2:
        m = st.selectbox(
            "월 선택",
            list(range(1, 13)),
            index=0,
            format_func=lambda x: f"{x:02d} (January)" if x == 1 else f"{x:02d}",
            key="temp_month_select",
        )

    dfm = df_temp_src[df_temp_src["연도"].between(y0, y1) & (df_temp_src["월"] == m)].copy()
    years = sorted(dfm["연도"].unique().tolist())
    if not years:
        st.caption("선택 구간에 기온 데이터가 없어.")
        return

    # 1~31 고정(월별 비교용)
    day_index = list(range(1, 32))
    pv = (
        dfm.pivot_table(index="일", columns="연도", values="평균기온(℃)", aggfunc="mean")
        .reindex(day_index)
        .reindex(columns=years)
    )

    col_mean = pv.mean(axis=0, skipna=True)
    pv2 = pd.concat([pd.DataFrame([col_mean], index=["평균"]), pv], axis=0)

    # 표시 순서: 평균, 31..01
    pv2 = pv2.loc[["평균"] + day_index[::-1]]

    y_labels = ["평균"] + [f"{d:02d}" for d in day_index[::-1]]
    x_labels = [str(y) for y in pv2.columns]

    z = pv2.values
    text = np.where(np.isnan(z), "", np.vectorize(lambda v: f"{v:.1f}")(z))

    fig = go.Figure(
        data=go.Heatmap(
            z=z,
            x=x_labels,
            y=y_labels,
            colorscale="RdBu_r",
            zmid=0,
            colorbar=dict(title="℃"),
            text=text,
            texttemplate="%{text}",
            textfont=dict(size=10),
        )
    )
    fig.update_layout(
        title=f"{m:02d}월 일일 평균기온 히트맵(선택연도 {len(x_labels)}개)",
        xaxis=dict(title="연도", side="top", type="category"),
        yaxis=dict(title="Day", autorange="reversed"),
        margin=dict(l=60, r=30, t=80, b=40),
        height=700,
    )
    st.plotly_chart(fig, use_container_width=True)


# ─────────────────────────────────────────────
# 탭1: Daily 공급량 분석
# ─────────────────────────────────────────────
def tab_daily_plan(df_daily: pd.DataFrame):
    st.subheader("📅 Daily 공급량 분석 — 최근 N년 패턴 기반 일별 계획")

    df_plan_file = load_monthly_plan()

    # 계획 연도: 엑셀에 있는 연도 + (실적 마지막 연도 + 1)  → 현재 데이터 기준 2027
    last_actual_year = int(df_daily["연도"].max())
    next_plan_year = last_actual_year + 1
    years_plan = sorted(set(df_plan_file["연"].unique().tolist()) | {next_plan_year})
    default_year_idx = years_plan.index(next_plan_year)

    col_y, col_m, _ = st.columns([1, 1, 2])
    with col_y:
        target_year = st.selectbox("계획 연도 선택", years_plan, index=default_year_idx)
    with col_m:
        target_month = st.selectbox("계획 월 선택", list(range(1, 13)), index=0, format_func=lambda m: f"{m}월")

    target_year = int(target_year)

    # 선택 연도의 월별 사업계획(엑셀 값 or 직접 입력) 반영
    df_plan_year = _plan_input_for_year(df_plan_file, target_year)
    df_plan = pd.concat(
        [df_plan_file[df_plan_file["연"] != target_year], df_plan_year],
        ignore_index=True,
    )
    plan_col = PLAN_COL

    if df_plan_year[PLAN_COL].notna().sum() == 0:
        st.info(f"{target_year}년 월별 사업계획(GJ)을 위 표에 입력하면 일별 분배가 계산돼.")
        return

    month_plan_val = df_plan_year.loc[df_plan_year["월"] == target_month, PLAN_COL].iloc[0]
    if pd.isna(month_plan_val):
        st.info(f"{target_year}년 {target_month}월 사업계획이 비어 있어. 위 표에 입력해줘.")
        return

    if not _calendar_covers_year(target_year):
        st.warning(
            f"{target_year}년 공휴일/명절 정보가 없어서 토·일만 '주말'로 구분 중이야. "
            "effective_days_calendar.xlsx 에 해당 연도를 추가하거나 `pip install holidays` 를 하면 자동 반영돼."
        )

    hist_years = [y for y in sorted(df_daily["연도"].unique()) if y < target_year]
    if len(hist_years) < 1:
        st.warning("해당 연도는 직전 연도가 없어 최근 N년 분석을 할 수 없어.")
        return

    slider_min = 1
    slider_max = max(1, min(10, len(hist_years)))

    col_slider, _ = st.columns([2, 3])
    with col_slider:
        recent_window = st.slider(
            "최근 몇 년 평균으로 비율을 계산할까?",
            min_value=slider_min,
            max_value=slider_max,
            value=min(3, slider_max),
            step=1,
            help="예: 3년을 선택하면 대상연도 이전 연도 중 해당월 실적이 '전체 일수' 채워진 가장 최근 3개 연도를 사용",
        )

    used_preview, partial_years = _pick_complete_years(df_daily, target_year, target_month, recent_window)
    partial_note = ""
    if partial_years:
        partial_note = f" (※ {', '.join(str(y) for y in partial_years)}년 {target_month}월은 일부 일자만 있어 제외)"

    st.caption(
        f"{target_year}년 {target_month}월 일별 계획 = 직전 연도 중 {target_month}월 실적이 전부 있는 "
        f"최근 {recent_window}년 패턴 × {target_year}년 {target_month}월 사업계획.{partial_note}"
    )

    df_result, df_mat, used_years, df_debug = make_daily_plan_table(
        df_daily=df_daily,
        df_plan=df_plan,
        target_year=target_year,
        target_month=target_month,
        recent_window=recent_window,
    )

    if df_result is None or len(used_years) == 0:
        st.warning("해당 연도/월에 대해 선택한 최근 N년 기준으로 계산할 수 있는 데이터가 없어.")
        return

    st.markdown(f"- 실제 학습에 사용된 연도(해당월 실적 전부 존재): **{', '.join(str(y) for y in used_years)}년 (총 {len(used_years)}개)**")

    plan_total_gj = mj_to_gj(float(df_result["예상공급량(MJ)"].sum()))
    st.markdown(
        f"**{target_year}년 {target_month}월 사업계획 제출 공급량 합계:** "
        f"`{plan_total_gj:,.0f} GJ`"
    )

    st.markdown("### 🧩 일별 공급량 분배 기준")
    st.markdown(
        """
- **주말/공휴일/명절**: **'요일(토/일) + 그 달의 n번째' 기준 평균** (공휴일/명절도 주말 패턴으로 묶음)
- **평일**: '평일1(월·금)' / '평일2(화·수·목)'로 구분
  기본은 **'요일 + 그 달의 n번째(1째 월요일, 2째 월요일...)' 기준 평균**
- 일부 케이스 데이터가 부족하면 **'요일 평균'으로 보정**
- 마지막에 **일별비율 합계가 1이 되도록 정규화(raw / SUM(raw))**
- **월 사업계획 × 일별비율**로 일별 예상공급량(GJ, 정수) 산출 → **그 달 마지막 일자 물량으로 보정해 월 합계(GJ)가 사업계획과 정확히 일치**
        """.strip()
    )

    st.markdown("#### 📌 월별 계획량(1~12월) & 연간 총량")
    df_plan_h = make_month_plan_horizontal(df_plan, target_year=int(target_year), plan_col=plan_col)
    df_plan_h_disp = format_table_generic(df_plan_h)
    show_table_no_index(df_plan_h_disp, height=160)

    st.markdown("#### 📋 1. 일별 비율, 예상 공급량 테이블")

    view = df_result.copy()
    total_row = {
        "연": "",
        "월": "",
        "일": "",
        "일자": "",
        "요일": "합계",
        "weekday_idx": "",
        "nth_dow": "",
        "구분": "",
        "공휴일여부": False,
        "최근N년_평균공급량(MJ)": view["최근N년_평균공급량(MJ)"].sum(),
        "최근N년_총공급량(MJ)": view["최근N년_총공급량(MJ)"].sum(),
        "일별비율": view["일별비율"].sum(),
        "예상공급량(MJ)": view["예상공급량(MJ)"].sum(),
    }
    view_with_total = pd.concat([view, pd.DataFrame([total_row])], ignore_index=True)

    view_show = _make_display_table_gj_m3(view_with_total)
    view_show = format_table_generic(view_show, percent_cols=["일별비율"])
    show_table_no_index(view_show, height=520)

    with st.expander("🔎 (검증) 대상월 '1째 월요일/2째 월요일...' 계산 확인 (weekday_idx/nth_dow/raw/비율)"):
        dbg_disp = format_table_generic(df_debug.copy(), percent_cols=["일별비율"])
        show_table_no_index(dbg_disp, height=420)

    st.markdown("#### 📊 2. 일별 예상 공급량 & 비율 그래프(평일1/평일2/주말 분리)")

    w1_df = view[view["구분"] == "평일1(월·금)"].copy()
    w2_df = view[view["구분"] == "평일2(화·수·목)"].copy()
    wend_df = view[view["구분"] == "주말/공휴일"].copy()

    fig = go.Figure()
    fig.add_bar(x=w1_df["일"], y=w1_df["예상공급량(MJ)"].apply(mj_to_gj), name="평일1(월·금) 예상공급량(GJ)")
    fig.add_bar(x=w2_df["일"], y=w2_df["예상공급량(MJ)"].apply(mj_to_gj), name="평일2(화·수·목) 예상공급량(GJ)")
    fig.add_bar(x=wend_df["일"], y=wend_df["예상공급량(MJ)"].apply(mj_to_gj), name="주말/공휴일 예상공급량(GJ)")
    fig.add_trace(
        go.Scatter(
            x=view["일"],
            y=view["일별비율"],
            mode="lines+markers",
            name=f"일별비율 (최근{len(used_years)}년 실제 사용)",
            yaxis="y2",
        )
    )

    fig.update_layout(
        title=(
            f"{target_year}년 {target_month}월 일별 공급량 계획 "
            f"(최근{recent_window}년 후보 중 실제 사용 {len(used_years)}년, {target_month}월 패턴 기반)"
        ),
        xaxis_title="일",
        yaxis=dict(title="예상 공급량 (GJ)"),
        yaxis2=dict(title="일별비율", overlaying="y", side="right"),
        barmode="group",
        margin=dict(l=20, r=20, t=60, b=40),
    )
    st.plotly_chart(fig, use_container_width=True)

    st.markdown("#### 🧊 3. 최근 N년 일별 실적 매트릭스")

    if df_mat is not None:
        df_mat_gj = _df_map(df_mat, mj_to_gj)
        fig_hm = go.Figure(
            data=go.Heatmap(
                z=df_mat_gj.values,
                x=[str(c) for c in df_mat_gj.columns],
                y=df_mat_gj.index,
                colorbar_title="공급량(GJ)",
                colorscale="RdBu_r",
            )
        )
        fig_hm.update_layout(
            title=f"최근 {len(used_years)}년 {target_month}월 일별 실적 공급량(GJ) 매트릭스",
            xaxis=dict(title="연도", type="category"),
            yaxis=dict(title="일", autorange="reversed"),
            margin=dict(l=40, r=40, t=60, b=40),
        )
        st.plotly_chart(fig_hm, use_container_width=False)

    st.markdown("#### 🧾 4. 구분별 비중 요약(평일1/평일2/주말)")

    summary = (
        view.groupby("구분", as_index=False)[["일별비율", "예상공급량(MJ)"]]
        .sum()
        .rename(columns={"일별비율": "일별비율합계"})
    )
    summary["예상공급량(GJ)"] = summary["예상공급량(MJ)"].apply(mj_to_gj).round(0)
    summary["예상공급량(㎥)"] = summary["예상공급량(MJ)"].apply(mj_to_m3).round(0)

    total_row_sum = {
        "구분": "합계",
        "일별비율합계": summary["일별비율합계"].sum(),
        "예상공급량(MJ)": summary["예상공급량(MJ)"].sum(),
        "예상공급량(GJ)": summary["예상공급량(GJ)"].sum(),
        "예상공급량(㎥)": summary["예상공급량(㎥)"].sum(),
    }
    summary = pd.concat([summary, pd.DataFrame([total_row_sum])], ignore_index=True)

    summary_show = summary[["구분", "일별비율합계", "예상공급량(GJ)", "예상공급량(㎥)"]].copy()
    summary_show = format_table_generic(summary_show, percent_cols=["일별비율합계"])
    show_table_no_index(summary_show, height=220)

    st.markdown("#### 💾 5. 일별 계획 엑셀 다운로드")

    buffer = BytesIO()
    sheet_name = f"{target_year}_{target_month:02d}_일별계획"

    excel_df = _make_display_table_gj_m3(view_with_total)

    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        excel_df.to_excel(writer, index=False, sheet_name=sheet_name)
        wb = writer.book
        ws = wb[sheet_name]

        for c in range(1, ws.max_column + 1):
            ws.cell(1, c).font = Font(bold=True)

        ws.freeze_panes = "A2"
        for row in ws.iter_rows(min_row=1, max_row=ws.max_row, min_col=1, max_col=ws.max_column):
            for cell in row:
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    st.download_button(
        label=f"📥 {target_year}년 {target_month}월 일별공급계획 다운로드 (Excel)",
        data=buffer.getvalue(),
        file_name=f"{target_year}_{target_month:02d}_일별공급계획.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    st.markdown("#### 🗂️ 6. 일일계획 다운로드(연간)")

    st.caption(f"{target_year}년 1~12월 사업계획을 각각 1일~말일로 나눈 연간 일별 계획이야. (위에서 입력/수정한 계획 반영)")

    annual_years = sorted(set(df_plan["연"].unique().tolist()) | {target_year})
    annual_year = st.selectbox(
        "연간 계획 연도 선택",
        annual_years,
        index=annual_years.index(target_year),
        key="annual_year_select",
    )

    annual_plan_vals = df_plan[df_plan["연"] == int(annual_year)][PLAN_COL]
    if annual_plan_vals.notna().sum() < 12:
        st.warning(f"{annual_year}년 사업계획이 12개월 모두 채워지지 않았어. 빈 달은 일별 계획이 비어서 나와.")

    buffer_year = BytesIO()
    df_year_daily, df_month_summary = _build_year_daily_plan(
        df_daily=df_daily,
        df_plan=df_plan,
        target_year=int(annual_year),
        recent_window=int(recent_window),
    )

    with pd.ExcelWriter(buffer_year, engine="openpyxl") as writer:
        df_year_daily.to_excel(writer, index=False, sheet_name="연간")
        df_month_summary.to_excel(writer, index=False, sheet_name="월 요약 계획")

        wb = writer.book
        ws_y = wb["연간"]
        ws_m = wb["월 요약 계획"]

        _format_excel_sheet(ws_y, freeze="A2", center=True)
        _format_excel_sheet(ws_m, freeze="A2", center=True)

        for c in range(1, ws_y.max_column + 1):
            ws_y.cell(1, c).font = Font(bold=True)
        for c in range(1, ws_m.max_column + 1):
            ws_m.cell(1, c).font = Font(bold=True)

        _add_cumulative_status_sheet(wb, annual_year=int(annual_year))

    st.download_button(
        label=f"📥 {annual_year}년 연간 일별공급계획 다운로드 (Excel)",
        data=buffer_year.getvalue(),
        file_name=f"{annual_year}_연간_일별공급계획.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="download_annual_excel",
    )


# ─────────────────────────────────────────────
# 탭2: Daily·Monthly 공급량 비교
# ─────────────────────────────────────────────
def tab_daily_monthly_compare(df: pd.DataFrame, df_temp_all: pd.DataFrame):
    min_year_model = int(df["연도"].min())
    max_year_model = int(df["연도"].max())

    st.subheader("📊 0. 상관도 분석 (공급량 vs 주요 변수)")

    df_corr_raw = load_corr_data()
    if df_corr_raw is None:
        st.caption("상관도분석.xlsx 파일이 없어서 상관도 매트릭스를 표시하지 못했어.")
    else:
        num_df = df_corr_raw.select_dtypes(include=["number"]).copy()
        num_cols = list(num_df.columns)

        if len(num_cols) >= 2:
            corr = num_df.corr()
            z = np.clip(corr.values, -0.7, 0.7)
            text = corr.round(2).astype(str).values

            fig_corr = go.Figure(
                data=go.Heatmap(
                    z=z,
                    x=corr.columns,
                    y=corr.index,
                    zmin=-0.7,
                    zmax=0.7,
                    zmid=0,
                    colorbar_title="상관계수",
                    text=text,
                    texttemplate="%{text}",
                    textfont=dict(size=10, color="black"),
                )
            )
            # ✅ 요청사항: 정사각형(셀 비율 포함)으로 보이도록 고정
            fig_corr.update_layout(
                xaxis_title="변수",
                yaxis_title="변수",
                xaxis=dict(side="top", tickangle=45, constrain="domain"),
                yaxis=dict(autorange="reversed", scaleanchor="x", scaleratio=1),
                width=700,
                height=700,
                margin=dict(l=90, r=30, t=90, b=90),
            )
            st.plotly_chart(fig_corr, use_container_width=False)
        else:
            st.caption("숫자 컬럼이 2개 미만이라 상관도 분석을 할 수 없어.")

    st.subheader("📚 ① 데이터 학습기간 선택 (3차 다항식 R² 계산용)")

    train_default_start = max(min_year_model, max_year_model - 4)
    train_start, train_end = st.slider(
        "학습에 사용할 연도 범위",
        min_value=min_year_model,
        max_value=max_year_model,
        value=(train_default_start, max_year_model),
        step=1,
    )

    st.caption(f"현재 학습 구간: **{train_start}년 ~ {train_end}년**")
    df_window = df[df["연도"].between(train_start, train_end)].copy()

    df_month = (
        df_window
        .groupby(["연도", "월"], as_index=False)
        .agg(공급량_MJ=("공급량(MJ)", "sum"), 평균기온=("평균기온(℃)", "mean"))
    )
    df_month["공급량_GJ"] = df_month["공급량_MJ"].apply(mj_to_gj)

    coef_m, y_pred_m, r2_m = fit_poly3_and_r2(df_month["평균기온"], df_month["공급량_GJ"])
    df_month["예측공급량_GJ"] = y_pred_m if y_pred_m is not None else np.nan

    df_window["공급량_GJ"] = df_window["공급량(MJ)"].apply(mj_to_gj)
    coef_d, y_pred_d, r2_d = fit_poly3_and_r2(df_window["평균기온(℃)"], df_window["공급량_GJ"])
    df_window["예측공급량_GJ"] = y_pred_d if y_pred_d is not None else np.nan

    st.markdown("##### 월평균 vs 일평균 기온 기반 R² 비교 (학습기간 기준)")
    col1, col2 = st.columns(2)
    with col1:
        st.markdown("**월 단위 모델 (월평균 기온 → 월별 공급량)**")
        if r2_m is not None:
            st.metric("R² (월평균 기온 사용)", f"{r2_m:.3f}")
            st.caption(f"사용 월 수: {len(df_month)}")
        else:
            st.write("월 단위 회귀에 필요한 데이터가 부족해.")

    with col2:
        st.markdown("**일 단위 모델 (일평균 기온 → 일별 공급량)**")
        if r2_d is not None:
            st.metric("R² (일평균 기온 사용)", f"{r2_d:.3f}")
            st.caption(f"사용 일 수: {len(df_window)}")
        else:
            st.write("일 단위 회귀에 필요한 데이터가 부족해.")

    st.subheader("📈 기온–공급량 관계 (실적 vs 3차 다항식 곡선)")
    col3, col4 = st.columns(2)
    with col3:
        if coef_m is not None:
            fig_m = plot_poly_fit(
                df_month["평균기온"], df_month["공급량_GJ"], coef_m,
                title="월단위: 월평균 기온 vs 월별 공급량(GJ)",
                x_label="월평균 기온 (℃)", y_label="월별 공급량 합계 (GJ)"
            )
            st.plotly_chart(fig_m, use_container_width=True)

    with col4:
        if coef_d is not None:
            fig_d = plot_poly_fit(
                df_window["평균기온(℃)"], df_window["공급량_GJ"], coef_d,
                title="일단위: 일평균 기온 vs 일별 공급량(GJ)",
                x_label="일평균 기온 (℃)", y_label="일별 공급량 (GJ)"
            )
            st.plotly_chart(fig_d, use_container_width=True)

    # ✅ 요청사항: 2번째 탭 가장 하단에 "일일 평균기온 히트맵" 추가
    st.divider()
    _render_daily_temp_heatmap(df_temp_all=df_temp_all)


# ─────────────────────────────────────────────
# 메인
# ─────────────────────────────────────────────
def main():
    try:
        df, df_temp_all, data_source = load_daily_data()
    except Exception as e:
        st.error(
            "일일실적 데이터를 불러오지 못했어. 구글 시트가 '링크가 있는 모든 사용자 보기 가능'인지, "
            f"시트 컬럼명(일자/공급량(MJ)/공급량(M3)/평균기온(℃))이 맞는지 확인해줘.\n\n오류: {e}"
        )
        st.stop()

    mode = st.sidebar.radio(
        "좌측 탭 선택",
        ("📅 Daily 공급량 분석", "📊 Daily·Monthly 공급량 비교"),
        index=0,
    )

    st.sidebar.markdown("---")
    st.sidebar.caption(f"데이터 출처: {data_source}")
    st.sidebar.caption(f"실적 마지막 일자: {df['일자'].max():%Y-%m-%d}")
    if st.sidebar.button("🔄 구글 시트 새로고침"):
        st.cache_data.clear()
        st.rerun()

    if mode == "📅 Daily 공급량 분석":
        st.title("도시가스 공급량 — 일별계획 예측")
        tab_daily_plan(df_daily=df)
    else:
        st.title("도시가스 공급량 — 일별 vs 월별 예측 검증")
        tab_daily_monthly_compare(df=df, df_temp_all=df_temp_all)


if __name__ == "__main__":
    main()
