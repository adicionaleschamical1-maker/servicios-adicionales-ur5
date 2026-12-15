from datetime import datetime, timedelta, timezone
from io import BytesIO
import pandas as pd
import qrcode
from PIL import Image, ImageDraw
import streamlit as st
import streamlit.components.v1 as components
from streamlit_gsheets import GSheetsConnection

TZ_AR = timezone(timedelta(hours=-3))

st.set_page_config(
    page_title="Servicios Adicionales UR5",
    page_icon="🛡️",
    layout="centered",
)

# --- PWA (Manifest + Service Worker) ---
components.html(
    """
    <script>
      const parentDoc = window.parent.document;
      if (!parentDoc.querySelector('link[rel="manifest"]')) {
        const link = parentDoc.createElement('link');
        link.rel = 'manifest';
        link.href = '/app/static/manifest.json';
        parentDoc.head.appendChild(link);
      }
      if (!parentDoc.querySelector('meta[name="apple-mobile-web-app-capable"]')) {
        const meta = parentDoc.createElement('meta');
        meta.name = 'apple-mobile-web-app-capable';
        meta.content = 'yes';
        parentDoc.head.appendChild(meta);
      }
      if ('serviceWorker' in window.parent.navigator) {
        window.parent.navigator.serviceWorker.register('/app/static/sw.js');
      }
    </script>
    """,
    height=0,
)


# --- FUNCIONES AUXILIARES ---
def normalizar_dni(valor) -> str:
    return "".join(filter(str.isdigit, str(valor))).strip()


def ahora_ar() -> datetime:
    return datetime.now(TZ_AR).replace(tzinfo=None)


def calcular_servicios(dt_ingreso: datetime, dt_egreso: datetime) -> int:
    """Bloques de 4 hs (240 min) con 31 min de tolerancia."""
    if dt_egreso <= dt_ingreso:
        dt_egreso += timedelta(days=1)
    minutos = int((dt_egreso - dt_ingreso).total_seconds() // 60)
    bloques = minutos // 240
    resto = minutos % 240
    serv = bloques + (1 if resto > 31 else 0)
    return max(1, serv) if minutos > 0 else 0


def generar_horarios() -> list[str]:
    return [f"{h:02d}:{m:02d}" for h in range(24) for m in (0, 30)]


def crear_cartel_qr(url: str, titulo: str, subtitulo: str) -> bytes:
    """Genera un PNG listo para imprimir con el nombre del objetivo y la acción."""
    qr = qrcode.QRCode(version=1, box_size=10, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    img_qr = qr.make_image(fill_color="black", back_color="white").convert("RGB")

    w, h = img_qr.size
    lienzo = Image.new("RGB", (w + 40, h + 110), "white")
    draw = ImageDraw.Draw(lienzo)
    draw.text((20, 18), titulo, fill="black")
    draw.text((20, 48), subtitulo, fill="black")
    lienzo.paste(img_qr, (20, 85))

    buf = BytesIO()
    lienzo.save(buf, format="PNG")
    return buf.getvalue()


# --- CONEXIÓN A GOOGLE SHEETS ---
conn = st.connection("gsheets", type=GSheetsConnection)
SHEET_MAESTRA = st.secrets["connections"]["gsheets"]["spreadsheet"]

COLS_REP = ["REPARTICION", "SHEET_URL", "HORA_LIMITE_SALIDA"]
COLS_LOG = [
    "ID_REGISTRO",
    "FECHA_HORA_REAL",
    "REPARTICION",
    "MOVIMIENTO",
    "DNI",
    "APELLIDO_NOMBRES",
    "JERARQUIA",
    "DEPENDENCIA",
    "FECHA_TURNO",
    "HORA_TURNO",
    "LIMITE_AUTO",
    "SERVICIOS",
    "ESTADO",
]


def cargar_reparticiones() -> pd.DataFrame:
    try:
        df = conn.read(spreadsheet=SHEET_MAESTRA, worksheet="REPARTICIONES", ttl=0)
        if df is None or df.empty:
            return pd.DataFrame(columns=COLS_REP)
        for c in COLS_REP:
            if c not in df.columns:
                df[c] = ""
        return df[COLS_REP].dropna(subset=["REPARTICION"])
    except Exception:
        return pd.DataFrame(columns=COLS_REP)


def cargar_log(sheet_url: str) -> pd.DataFrame:
    try:
        df = conn.read(spreadsheet=sheet_url, worksheet="LOG_FICHADAS", ttl=0)
        if df is None or df.empty:
            return pd.DataFrame(columns=COLS_LOG)
        for c in COLS_LOG:
            if c not in df.columns:
                df[c] = ""
        return df[COLS_LOG]
    except Exception:
        return pd.DataFrame(columns=COLS_LOG)


# --- LECTURA DE PARÁMETROS DEL QR ---
qp = st.query_params
mov_qr = qp.get("mov", "").upper().strip()  # INGRESO o SALIDA
rep_qr = qp.get("rep", "").replace("_", " ").upper().strip()

st.title("🛡️ Servicios Adicionales UR5")
st.caption("Unidad Regional Quinta — Chamical")

df_reps = cargar_reparticiones()

# Si el efectivo escaneó un QR válido, va directo a fichar sin mostrar el menú
if mov_qr in ("INGRESO", "SALIDA") and rep_qr:
    vista = "Fichar Servicio"
else:
    vista = st.radio(
        "Seleccioná una opción:",
        ["Fichar Servicio", "Panel Administrador"],
        horizontal=True,
    )

# ==============================================================================
# VISTA 1: FICHAR SERVICIO (EFECTIVO)
# ==============================================================================
if vista == "Fichar Servicio":
    if df_reps.empty:
        st.info("Todavía no hay reparticiones cargadas. Entrá a **Panel Administrador** para agregar la primera.")
        st.stop()

    lista_reps = df_reps["REPARTICION"].str.upper().str.strip().tolist()

    # Si no vino por QR (o no tiene lector), elige repartición y movimiento en pantalla
    if not mov_qr or not rep_qr:
        c1, c2 = st.columns(2)
        with c1:
            rep_qr = st.selectbox("Objetivo / Repartición:", lista_reps)
        with c2:
            mov_qr = st.selectbox("Movimiento:", ["INGRESO", "SALIDA"])

    fila_rep = df_reps[df_reps["REPARTICION"].str.upper().str.strip() == rep_qr]
    if fila_rep.empty:
        st.error(f"La repartición '{rep_qr}' no está registrada.")
        st.stop()

    sheet_rep_url = fila_rep.iloc[0]["SHEET_URL"]
    hora_lim_cfg = str(fila_rep.iloc[0].get("HORA_LIMITE_SALIDA", "07:00")).strip() or "07:00"

    badge = "🟢" if mov_qr == "INGRESO" else "🔴"
    st.subheader(f"{badge} {mov_qr} — {rep_qr}")

    dni_txt = st.text_input("Ingresá tu DNI (sin puntos):", max_chars=10, placeholder="Ej: 30588807")

    if dni_txt:
        dni_limpio = normalizar_dni(dni_txt)
        try:
            df_gen = conn.read(spreadsheet=sheet_rep_url, worksheet="GENERAL", ttl=30)
        except Exception:
            st.error("No se pudo abrir la planilla de esta repartición. Verificá que esté compartida con el robot.")
            st.stop()

        df_gen["DNI_NORM"] = df_gen["DNI"].apply(normalizar_dni)
        match = df_gen[df_gen["DNI_NORM"] == dni_limpio]

        if match.empty:
            st.error("DNI no encontrado en la pestaña GENERAL de esta repartición.")
        else:
            ef = match.iloc[0]
            st.success(f"**{ef['JERARQUIA']} {ef['APELLIDO Y NOMBRES']}** — {ef['DEPENDENCIA']}")

            ahora = ahora_ar()
            col_f, col_h = st.columns(2)
            with col_f:
                fecha_sel = st.date_input("Fecha:", value=ahora.date())
            with col_h:
                horarios = generar_horarios()
                h_sug = f"{ahora.hour:02d}:{'30' if ahora.minute >= 30 else '00'}"
                hora_sel = st.selectbox(
                    f"Hora de {mov_qr.lower()}:",
                    horarios,
                    index=horarios.index(h_sug) if h_sug in horarios else 0,
                )

            if st.button(f"Confirmar {mov_qr}", type="primary", use_container_width=True):
                df_log = cargar_log(sheet_rep_url)
                df_log["DNI_NORM"] = df_log["DNI"].apply(normalizar_dni)

                ts_real = ahora.strftime("%d/%m/%Y %H:%M:%S")
                fecha_str = fecha_sel.strftime("%d/%m/%Y")
                reg_id = f"REG-{ahora.strftime('%Y%m%d%H%M%S')}-{dni_limpio[-3:]}"

                abiertos = df_log[
                    (df_log["DNI_NORM"] == dni_limpio)
                    & (df_log["MOVIMIENTO"] == "INGRESO")
                    & (df_log["ESTADO"] == "ABIERTO")
                ]

                if mov_qr == "INGRESO":
                    if not abiertos.empty:
                        ult = abiertos.iloc[-1]
                        st.warning(
                            f"⚠️ Ya registraste tu INGRESO el **{ult['FECHA_TURNO']} a las {ult['HORA_TURNO']} hs**. "
                            "Si ya terminaste tu turno, marcá **SALIDA**."
                        )
                    else:
                        # Calcular fecha/hora límite automática por si olvida marcar salida
                        dt_ing = datetime.strptime(f"{fecha_str} {hora_sel}", "%d/%m/%Y %H:%M")
                        hh_l, mm_l = map(int, hora_lim_cfg.split(":")[:2])
                        dt_lim = dt_ing.replace(hour=hh_l, minute=mm_l, second=0)
                        if dt_lim <= dt_ing:
                            dt_lim += timedelta(days=1)

                        nueva = pd.DataFrame(
                            [
                                {
                                    "ID_REGISTRO": reg_id,
                                    "FECHA_HORA_REAL": ts_real,
                                    "REPARTICION": rep_qr,
                                    "MOVIMIENTO": "INGRESO",
                                    "DNI": dni_limpio,
                                    "APELLIDO_NOMBRES": ef["APELLIDO Y NOMBRES"],
                                    "JERARQUIA": ef["JERARQUIA"],
                                    "DEPENDENCIA": ef["DEPENDENCIA"],
                                    "FECHA_TURNO": fecha_str,
                                    "HORA_TURNO": hora_sel,
                                    "LIMITE_AUTO": dt_lim.strftime("%d/%m/%Y %H:%M"),
                                    "SERVICIOS": 0,
                                    "ESTADO": "ABIERTO",
                                }
                            ]
                        )
                        df_out = pd.concat([df_log.drop(columns=["DNI_NORM"]), nueva], ignore_index=True)
                        conn.update(spreadsheet=sheet_rep_url, worksheet="LOG_FICHADAS", data=df_out)
                        st.balloons()
                        st.success(f"✅ INGRESO registrado a las {hora_sel} hs ({fecha_str}).")

                elif mov_qr == "SALIDA":
                    if abiertos.empty:
                        st.warning("⚠️ No tenés un INGRESO abierto o ya marcaste tu salida.")
                    else:
                        idx_ing = abiertos.index[-1]
                        fila_ing = df_log.loc[idx_ing]
                        dt_ing = datetime.strptime(
                            f"{fila_ing['FECHA_TURNO']} {fila_ing['HORA_TURNO']}", "%d/%m/%Y %H:%M"
                        )
                        dt_sal = datetime.strptime(f"{fecha_str} {hora_sel}", "%d/%m/%Y %H:%M")
                        servs = calcular_servicios(dt_ing, dt_sal)

                        df_log.loc[idx_ing, "ESTADO"] = "CERRADO_QR"
                        nueva = pd.DataFrame(
                            [
                                {
                                    "ID_REGISTRO": reg_id,
                                    "FECHA_HORA_REAL": ts_real,
                                    "REPARTICION": rep_qr,
                                    "MOVIMIENTO": "SALIDA",
                                    "DNI": dni_limpio,
                                    "APELLIDO_NOMBRES": ef["APELLIDO Y NOMBRES"],
                                    "JERARQUIA": ef["JERARQUIA"],
                                    "DEPENDENCIA": ef["DEPENDENCIA"],
                                    "FECHA_TURNO": fecha_str,
                                    "HORA_TURNO": hora_sel,
                                    "LIMITE_AUTO": "",
                                    "SERVICIOS": int(servs),
                                    "ESTADO": "COMPLETADO",
                                }
                            ]
                        )
                        df_out = pd.concat([df_log.drop(columns=["DNI_NORM"]), nueva], ignore_index=True)
                        conn.update(spreadsheet=sheet_rep_url, worksheet="LOG_FICHADAS", data=df_out)
                        st.success(f"✅ SALIDA registrada ({hora_sel} hs). Se computaron **{servs} servicio(s)**.")

# ==============================================================================
# VISTA 2: PANEL ADMINISTRADOR
# ==============================================================================
elif vista == "Panel Administrador":
    clave = st.text_input("Clave de Administrador:", type="password")
    if clave != st.secrets.get("admin_password", "ur5admin"):
        if clave:
            st.error("Clave incorrecta.")
        st.stop()

    tab_qr, tab_cierre = st.tabs(["🏢 Reparticiones y QR", "📊 Control y Cargar Columna E"])

    # --- PESTAÑA 1: CARGAR PLANILLAS Y GENERAR QR ---
    with tab_qr:
        st.subheader("1. Agregar Repartición")
        with st.form("form_nueva_rep", clear_on_submit=True):
            nom_rep = st.text_input("Nombre de la Repartición:", placeholder="Ej: PANELES SOLARES")
            url_rep = st.text_input(
                "Enlace (URL) de su planilla de Google Sheets:",
                placeholder="https://docs.google.com/spreadsheets/d/...",
            )
            lim_rep = st.selectbox(
                "Hora límite automática (si el efectivo olvida marcar salida):",
                generar_horarios(),
                index=14,  # 07:00 por defecto
            )
            guardar = st.form_submit_button("💾 Guardar Repartición", type="primary")

            if guardar:
                if not nom_rep.strip() or not url_rep.strip().startswith("http"):
                    st.error("Completá el nombre y pegá el enlace válido de Google Sheets.")
                else:
                    nom_clean = nom_rep.strip().upper()
                    df_actual = df_reps[df_reps["REPARTICION"].str.upper().str.strip() != nom_clean]
                    nueva_rep = pd.DataFrame(
                        [
                            {
                                "REPARTICION": nom_clean,
                                "SHEET_URL": url_rep.strip(),
                                "HORA_LIMITE_SALIDA": lim_rep,
                            }
                        ]
                    )
                    df_guardada = pd.concat([df_actual, nueva_rep], ignore_index=True)
                    conn.update(spreadsheet=SHEET_MAESTRA, worksheet="REPARTICIONES", data=df_guardada)
                    st.success(f"✅ Repartición **{nom_clean}** guardada.")
                    st.rerun()

        st.divider()
        st.subheader("2. Generar Carteles QR (Ingreso y Salida)")

        if df_reps.empty:
            st.info("Agregá una repartición arriba para generar sus códigos QR.")
        else:
            app_url = st.text_input(
                "Enlace de esta PWA:",
                value="https://servicios-adicionales-ur5-kkuvvyaeo2n3phhgw3krtj.streamlit.app",
            )
            rep_sel = st.selectbox(
                "Elegí la repartición:",
                df_reps["REPARTICION"].str.upper().str.strip().tolist(),
            )
            slug = rep_sel.replace(" ", "_")
            url_ingreso = f"{app_url.rstrip('/')}/?mov=INGRESO&rep={slug}"
            url_salida = f"{app_url.rstrip('/')}/?mov=SALIDA&rep={slug}"

            col1, col2 = st.columns(2)
            with col1:
                st.markdown("**🟢 QR INGRESO**")
                png_ing = crear_cartel_qr(url_ingreso, rep_sel, "QR DE INGRESO (ENTRADA)")
                st.image(png_ing)
                st.download_button(
                    "⬇️ Descargar QR Ingreso",
                    data=png_ing,
                    file_name=f"QR_INGRESO_{slug}.png",
                    mime="image/png",
                    use_container_width=True,
                )
            with col2:
                st.markdown("**🔴 QR SALIDA**")
                png_sal = crear_cartel_qr(url_salida, rep_sel, "QR DE SALIDA (EGRESO)")
                st.image(png_sal)
                st.download_button(
                    "⬇️ Descargar QR Salida",
                    data=png_sal,
                    file_name=f"QR_SALIDA_{slug}.png",
                    mime="image/png",
                    use_container_width=True,
                )

    # --- PESTAÑA 2: CONTROL DE FICHADAS Y VOLCADO DIRECTO A COLUMNA E ---
    with tab_cierre:
        if df_reps.empty:
            st.info("Primero cargá una repartición en la primera pestaña.")
        else:
            rep_ctrl = st.selectbox(
                "Seleccionar Repartición:",
                df_reps["REPARTICION"].str.upper().str.strip().tolist(),
                key="rep_ctrl",
            )
            url_sh = df_reps[df_reps["REPARTICION"].str.upper().str.strip() == rep_ctrl].iloc[0]["SHEET_URL"]
            df_log = cargar_log(url_sh)

            # Cerrar automáticamente turnos abiertos que superaron su límite
            ahora = ahora_ar()
            abiertos = df_log[(df_log["MOVIMIENTO"] == "INGRESO") & (df_log["ESTADO"] == "ABIERTO")]
            vencidos = []
            for idx, r in abiertos.iterrows():
                lim_s = str(r.get("LIMITE_AUTO", "")).strip()
                if lim_s:
                    try:
                        dt_lim = datetime.strptime(lim_s, "%d/%m/%Y %H:%M")
                        if ahora >= dt_lim:
                            vencidos.append((idx, r, dt_lim))
                    except Exception:
                        pass

            if vencidos:
                st.warning(f"⚠️ Hay {len(vencidos)} efectivo(s) que olvidaron marcar salida y superaron el límite.")
                if st.button("⚡ Cerrar turnos olvidados automáticamente"):
                    nuevos_sal = []
                    for idx, r, dt_lim in vencidos:
                        dt_ing = datetime.strptime(f"{r['FECHA_TURNO']} {r['HORA_TURNO']}", "%d/%m/%Y %H:%M")
                        servs = calcular_servicios(dt_ing, dt_lim)
                        df_log.loc[idx, "ESTADO"] = "CERRADO_AUTO"
                        nuevos_sal.append(
                            {
                                "ID_REGISTRO": f"AUTO-{ahora.strftime('%Y%m%d%H%M%S')}-{str(r['DNI'])[-3:]}",
                                "FECHA_HORA_REAL": ahora.strftime("%d/%m/%Y %H:%M:%S"),
                                "REPARTICION": rep_ctrl,
                                "MOVIMIENTO": "SALIDA",
                                "DNI": r["DNI"],
                                "APELLIDO_NOMBRES": r["APELLIDO_NOMBRES"],
                                "JERARQUIA": r["JERARQUIA"],
                                "DEPENDENCIA": r["DEPENDENCIA"],
                                "FECHA_TURNO": dt_lim.strftime("%d/%m/%Y"),
                                "HORA_TURNO": dt_lim.strftime("%H:%M"),
                                "LIMITE_AUTO": r["LIMITE_AUTO"],
                                "SERVICIOS": int(servs),
                                "ESTADO": "COMPLETADO",
                            }
                        )
                    df_log = pd.concat([df_log, pd.DataFrame(nuevos_sal)], ignore_index=True)
                    conn.update(spreadsheet=url_sh, worksheet="LOG_FICHADAS", data=df_log)
                    st.success("Turnos cerrados con la hora límite.")
                    st.rerun()

            c_d1, c_d2 = st.columns(2)
            with c_d1:
                f_desde = st.date_input("Desde:", value=ahora.date().replace(day=1))
            with c_d2:
                f_hasta = st.date_input("Hasta:", value=ahora.date())

            if not df_log.empty:
                df_log["FECHA_DT"] = pd.to_datetime(df_log["FECHA_TURNO"], format="%d/%m/%Y", errors="coerce")
                mask = (
                    (df_log["MOVIMIENTO"] == "SALIDA")
                    & (df_log["FECHA_DT"] >= pd.to_datetime(f_desde))
                    & (df_log["FECHA_DT"] <= pd.to_datetime(f_hasta))
                )
                df_per = df_log[mask].copy()

                if df_per.empty:
                    st.info("No hay salidas registradas en ese rango de fechas.")
                else:
                    df_per["DNI_NORM"] = df_per["DNI"].apply(normalizar_dni)
                    df_per["SERVICIOS"] = pd.to_numeric(df_per["SERVICIOS"], errors="coerce").fillna(0)
                    resumen = (
                        df_per.groupby(["DNI_NORM", "APELLIDO_NOMBRES", "JERARQUIA"], as_index=False)["SERVICIOS"]
                        .sum()
                    )
                    resumen["SERVICIOS"] = resumen["SERVICIOS"].astype(int)
                    st.dataframe(resumen, use_container_width=True)

                    if st.button("🚀 Cargar Servicios en Columna E de GENERAL", type="primary", use_container_width=True):
                        df_gen = conn.read(spreadsheet=url_sh, worksheet="GENERAL", ttl=0)
                        mapa_serv = dict(zip(resumen["DNI_NORM"], resumen["SERVICIOS"]))

                        def asignar_serv(dni_val):
                            d = normalizar_dni(dni_val)
                            return mapa_serv[d] if d in mapa_serv and mapa_serv[d] > 0 else ""

                        df_gen["SERV."] = df_gen["DNI"].apply(asignar_serv)
                        conn.update(spreadsheet=url_sh, worksheet="GENERAL", data=df_gen)
                        st.success(
                            "✅ ¡Columna E (SERV.) actualizada en GENERAL! Ya podés ejecutar tu macro CIERRE DE MES en Sheets."
                        )

            with st.expander("Ver historial completo de fichadas"):
                st.dataframe(df_log.iloc[::-1], use_container_width=True)
