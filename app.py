from datetime import datetime, timedelta, timezone
from io import BytesIO
import pandas as pd
import qrcode
import requests
import streamlit as st
import streamlit.components.v1 as components
from streamlit_gsheets import GSheetsConnection

TZ_AR = timezone(timedelta(hours=-3))

st.set_page_config(
    page_title="Servicios Adicionales UR5",
    page_icon="🛡️",
    layout="centered",
)

# Inyección de PWA + Sincronizador automático de cola offline al recuperar señal
SYNC_URL = st.secrets.get("apps_script_maestro_url", "")
components.html(
    f"""
    <script>
      const parentDoc = window.parent.document;
      if (!parentDoc.querySelector('link[rel="manifest"]')) {{
        const link = parentDoc.createElement('link');
        link.rel = 'manifest';
        link.href = '/app/static/manifest.json';
        parentDoc.head.appendChild(link);
      }}
      if (!parentDoc.querySelector('meta[name="apple-mobile-web-app-capable"]')) {{
        const meta = parentDoc.createElement('meta');
        meta.name = 'apple-mobile-web-app-capable';
        meta.content = 'yes';
        parentDoc.head.appendChild(meta);
      }}
      if ('serviceWorker' in window.parent.navigator) {{
        window.parent.navigator.serviceWorker.register('/app/static/sw.js');
      }}

      // Guardar endpoint de sincronización en el teléfono y despachar cola si volvió internet
      const syncUrl = "{SYNC_URL}";
      if (syncUrl) {{
        window.parent.localStorage.setItem('ur5_sync_url', syncUrl);
      }}
      async function syncPendientes() {{
        const cola = JSON.parse(window.parent.localStorage.getItem('ur5_cola_offline') || '[]');
        if (!syncUrl || cola.length === 0 || !window.parent.navigator.onLine) return;
        const restantes = [];
        for (const item of cola) {{
          try {{
            const r = await fetch(syncUrl, {{
              method: 'POST',
              body: JSON.stringify({{ tipo: 'FICHADA_OFFLINE', registro: item }})
            }});
            if (!r.ok) restantes.push(item);
          }} catch (e) {{
            restantes.push(item);
          }}
        }}
        window.parent.localStorage.setItem('ur5_cola_offline', JSON.stringify(restantes));
      }}
      syncPendientes();
    </script>
    """,
    height=0,
)


# --- FUNCIONES DE LÓGICA Y CÁLCULO ---
def normalizar_dni(valor) -> str:
    return "".join(filter(str.isdigit, str(valor))).strip()


def ahora_ar() -> datetime:
    return datetime.now(TZ_AR).replace(tzinfo=None)


def calcular_servicios(
    dt_ingreso: datetime, dt_egreso: datetime, tolerancia_min: int = 31
) -> int:
    if dt_egreso <= dt_ingreso:
        dt_egreso += timedelta(days=1)
    minutos_totales = int((dt_egreso - dt_ingreso).total_seconds() // 60)
    bloques = minutos_totales // 240
    resto = minutos_totales % 240
    servicios = bloques + (1 if resto > tolerancia_min else 0)
    return max(1, servicios) if minutos_totales > 0 else 0


def generar_horarios() -> list[str]:
    return [f"{h:02d}:{m:02d}" for h in range(24) for m in (0, 30)]


def generar_qr_bytes(url: str) -> bytes:
    qr = qrcode.QRCode(version=1, box_size=10, border=3)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def dia_en_rango(fecha_dt: datetime, regla_dias: str) -> bool:
    wd = fecha_dt.weekday()  # 0=Lun ... 6=Dom
    regla = str(regla_dias).upper().strip()
    if regla == "TODOS":
        return True
    if regla == "LUN-VIE":
        return wd <= 4
    if regla == "SAB-DOM":
        return wd >= 5
    return True


def obtener_limite_turno(
    df_turnos: pd.DataFrame, reparticion: str, dt_ingreso: datetime
):
    """Busca la hora límite de fin configurada para esa repartición y día."""
    if df_turnos.empty:
        return None, 31
    sub = df_turnos[
        df_turnos["REPARTICION"].str.upper().str.strip() == reparticion
    ]
    for _, row in sub.iterrows():
        if dia_en_rango(dt_ingreso, row.get("DIAS", "TODOS")):
            h_fin = str(row.get("HORA_FIN", "")).strip()
            tol = int(pd.to_numeric(row.get("TOLERANCIA_MIN", 31), errors="coerce") or 31)
            if ":" in h_fin:
                hh, mm = map(int, h_fin.split(":")[:2])
                dt_lim = dt_ingreso.replace(hour=hh, minute=mm, second=0)
                if dt_lim <= dt_ingreso:
                    dt_lim += timedelta(days=1)
                return dt_lim, tol
    return None, 31


# --- CONEXIÓN A GOOGLE SHEETS ---
conn = st.connection("gsheets", type=GSheetsConnection)


def leer_hoja_segura(sheet_url: str, worksheet: str, columnas_default: list):
    try:
        df = conn.read(spreadsheet=sheet_url, worksheet=worksheet, ttl=0)
        if df is None or df.empty:
            return pd.DataFrame(columns=columnas_default)
        for c in columnas_default:
            if c not in df.columns:
                df[c] = ""
        return df
    except Exception:
        return pd.DataFrame(columns=columnas_default)


COLS_REP = ["CODIGO", "REPARTICION", "SHEET_URL", "WEBAPP_URL"]
COLS_TURNOS = ["REPARTICION", "DIAS", "HORA_INICIO", "HORA_FIN", "TOLERANCIA_MIN"]
COLS_LOG = [
    "ID_REGISTRO",
    "TIMESTAMP_SERVIDOR",
    "REPARTICION",
    "ACCION",
    "DNI",
    "APELLIDO_NOMBRES",
    "JERARQUIA",
    "DEPENDENCIA",
    "FECHA_DECLARADA",
    "HORA_DECLARADA",
    "HORA_LIMITE_AUTO",
    "SERVICIOS_CALCULADOS",
    "ESTADO",
    "ORIGEN",
]

SHEET_CONFIG_URL = st.secrets["connections"]["gsheets"]["spreadsheet"]
df_reps = leer_hoja_segura(SHEET_CONFIG_URL, "REPARTICIONES", COLS_REP)
df_turnos = leer_hoja_segura(SHEET_CONFIG_URL, "TURNOS", COLS_TURNOS)

# --- DETECCIÓN DE PARÁMETROS QR O CÓDIGO CORTO ---
qp = st.query_params
accion_qr = qp.get("accion", "").upper().strip()
rep_qr = qp.get("rep", "").replace("_", " ").upper().strip()

st.title("🛡️ Control de Servicios Adicionales")
st.caption("Unidad Regional Quinta — Chamical")

if accion_qr in ("INGRESO", "EGRESO") and rep_qr:
    modo = "Fichada"
else:
    modo = st.radio(
        "Seleccioná una opción:",
        ["Fichada", "Panel Administrador"],
        horizontal=True,
    )

# ==============================================================================
# VISTA 1: FICHADA DE EFECTIVOS (QR / CÓDIGO CORTO / SELECCIÓN MANUAL)
# ==============================================================================
if modo == "Fichada":
    if df_reps.empty:
        st.warning(
            "Aún no hay reparticiones configuradas. Ingresá al Panel Administrador para dar de alta la primera."
        )
        st.stop()

    # Si no vino por QR, permitir ingreso por Código Corto o selección directa
    if not accion_qr or not rep_qr:
        st.info(
            "Si no tenés lector QR, ingresá el **Código Corto** del cartel o elegí el puesto manualmente."
        )
        cod_input = st.text_input(
            "Código corto del cartel (ej. PS-1):", placeholder="Opcional"
        ).upper().strip()
        if cod_input and not df_reps.empty:
            # Formato esperado: CODIGO-1 (Ingreso) o CODIGO-2 (Egreso)
            partes = cod_input.split("-")
            if len(partes) == 2 and partes[1] in ("1", "2"):
                match_cod = df_reps[
                    df_reps["CODIGO"].str.upper().str.strip() == partes[0]
                ]
                if not match_cod.empty:
                    rep_qr = match_cod.iloc[0]["REPARTICION"].upper().strip()
                    accion_qr = "INGRESO" if partes[1] == "1" else "EGRESO"

        if not accion_qr or not rep_qr:
            c_sel1, c_sel2 = st.columns(2)
            with c_sel1:
                rep_qr = st.selectbox(
                    "Repartición:",
                    df_reps["REPARTICION"].str.upper().str.strip().tolist(),
                )
            with c_sel2:
                accion_qr = st.selectbox("Movimiento:", ["INGRESO", "EGRESO"])

    # Buscar planilla correspondiente a la repartición elegida
    rep_row = df_reps[
        df_reps["REPARTICION"].str.upper().str.strip() == rep_qr
    ]
    if rep_row.empty:
        st.error(f"La repartición '{rep_qr}' no está dada de alta en CONFIG.")
        st.stop()

    sheet_rep_url = rep_row.iloc[0]["SHEET_URL"]

    icono = "🟢" if accion_qr == "INGRESO" else "🔴"
    st.subheader(f"{icono} {accion_qr} — {rep_qr}")

    dni_in = st.text_input(
        "Ingresá tu DNI (sin puntos):", max_chars=10, placeholder="Ej: 30588807"
    )

    if dni_in:
        dni_limpio = normalizar_dni(dni_in)
        df_general = conn.read(spreadsheet=sheet_rep_url, worksheet="GENERAL", ttl=30)
        df_general["DNI_NORM"] = df_general["DNI"].apply(normalizar_dni)
        efectivo_df = df_general[df_general["DNI_NORM"] == dni_limpio]

        if efectivo_df.empty:
            st.error("DNI no registrado en el padrón GENERAL de esta repartición.")
        else:
            ef = efectivo_df.iloc[0]
            st.success(
                f"**{ef['JERARQUIA']} {ef['APELLIDO Y NOMBRES']}**\n\n"
                f"Dependencia: **{ef['DEPENDENCIA']}**"
            )

            ahora = ahora_ar()
            col1, col2 = st.columns(2)
            with col1:
                fecha_sel = st.date_input("Fecha:", value=ahora.date())
            with col2:
                horarios = generar_horarios()
                h_def = f"{ahora.hour:02d}:{'30' if ahora.minute >= 30 else '00'}"
                hora_sel = st.selectbox(
                    f"Horario de {accion_qr.lower()}:",
                    horarios,
                    index=horarios.index(h_def) if h_def in horarios else 0,
                )

            if st.button(
                f"Confirmar {accion_qr}",
                type="primary",
                use_container_width=True,
            ):
                df_log = leer_hoja_segura(sheet_rep_url, "LOG_FICHADAS", COLS_LOG)
                df_log["DNI_NORM"] = df_log["DNI"].apply(normalizar_dni)

                ts_srv = ahora.strftime("%d/%m/%Y %H:%M:%S")
                fecha_str = fecha_sel.strftime("%d/%m/%Y")
                reg_id = f"REG-{ahora.strftime('%Y%m%d%H%M%S')}-{dni_limpio[-3:]}"

                abiertos = df_log[
                    (df_log["DNI_NORM"] == dni_limpio)
                    & (df_log["ACCION"] == "INGRESO")
                    & (df_log["ESTADO"] == "ABIERTO")
                ]

                if accion_qr == "INGRESO":
                    if not abiertos.empty:
                        ult = abiertos.iloc[-1]
                        st.warning(
                            f"⚠️ Ya escaneaste el QR de INGRESO el **{ult['FECHA_DECLARADA']} a las {ult['HORA_DECLARADA']} hs** y sigue abierto. "
                            "Si estás saliendo del servicio, utilizá el QR de **EGRESO**."
                        )
                    else:
                        dt_ing = datetime.strptime(
                            f"{fecha_str} {hora_sel}", "%d/%m/%Y %H:%M"
                        )
                        dt_lim, _ = obtener_limite_turno(df_turnos, rep_qr, dt_ing)
                        lim_str = (
                            dt_lim.strftime("%d/%m/%Y %H:%M") if dt_lim else ""
                        )

                        nueva = pd.DataFrame(
                            [
                                {
                                    "ID_REGISTRO": reg_id,
                                    "TIMESTAMP_SERVIDOR": ts_srv,
                                    "REPARTICION": rep_qr,
                                    "ACCION": "INGRESO",
                                    "DNI": dni_limpio,
                                    "APELLIDO_NOMBRES": ef["APELLIDO Y NOMBRES"],
                                    "JERARQUIA": ef["JERARQUIA"],
                                    "DEPENDENCIA": ef["DEPENDENCIA"],
                                    "FECHA_DECLARADA": fecha_str,
                                    "HORA_DECLARADA": hora_sel,
                                    "HORA_LIMITE_AUTO": lim_str,
                                    "SERVICIOS_CALCULADOS": 0,
                                    "ESTADO": "ABIERTO",
                                    "ORIGEN": "QR_ONLINE",
                                }
                            ]
                        )
                        df_out = pd.concat(
                            [df_log.drop(columns=["DNI_NORM"]), nueva],
                            ignore_index=True,
                        )
                        conn.update(
                            spreadsheet=sheet_rep_url,
                            worksheet="LOG_FICHADAS",
                            data=df_out,
                        )
                        st.balloons()
                        st.success(
                            f"✅ INGRESO registrado ({fecha_str} - {hora_sel} hs)."
                        )

                elif accion_qr == "EGRESO":
                    if abiertos.empty:
                        st.warning(
                            "⚠️ No tenés un INGRESO abierto registrado o ya marcaste tu salida anteriormente."
                        )
                    else:
                        idx_ing = abiertos.index[-1]
                        fila_ing = df_log.loc[idx_ing]
                        dt_ing = datetime.strptime(
                            f"{fila_ing['FECHA_DECLARADA']} {fila_ing['HORA_DECLARADA']}",
                            "%d/%m/%Y %H:%M",
                        )
                        dt_egr = datetime.strptime(
                            f"{fecha_str} {hora_sel}", "%d/%m/%Y %H:%M"
                        )
                        _, tol = obtener_limite_turno(df_turnos, rep_qr, dt_ing)
                        servs = calcular_servicios(dt_ing, dt_egr, tol)

                        df_log.loc[idx_ing, "ESTADO"] = "CERRADO_QR"
                        nueva = pd.DataFrame(
                            [
                                {
                                    "ID_REGISTRO": reg_id,
                                    "TIMESTAMP_SERVIDOR": ts_srv,
                                    "REPARTICION": rep_qr,
                                    "ACCION": "EGRESO",
                                    "DNI": dni_limpio,
                                    "APELLIDO_NOMBRES": ef["APELLIDO Y NOMBRES"],
                                    "JERARQUIA": ef["JERARQUIA"],
                                    "DEPENDENCIA": ef["DEPENDENCIA"],
                                    "FECHA_DECLARADA": fecha_str,
                                    "HORA_DECLARADA": hora_sel,
                                    "HORA_LIMITE_AUTO": "",
                                    "SERVICIOS_CALCULADOS": int(servs),
                                    "ESTADO": "LISTO_VOLCADO",
                                    "ORIGEN": "QR_ONLINE",
                                }
                            ]
                        )
                        df_out = pd.concat(
                            [df_log.drop(columns=["DNI_NORM"]), nueva],
                            ignore_index=True,
                        )
                        conn.update(
                            spreadsheet=sheet_rep_url,
                            worksheet="LOG_FICHADAS",
                            data=df_out,
                        )
                        st.success(
                            f"✅ EGRESO registrado ({hora_sel} hs). Total computado: **{servs} servicio(s)**."
                        )

# ==============================================================================
# VISTA 2: PANEL DE ADMINISTRADOR
# ==============================================================================
elif modo == "Panel Administrador":
    clave = st.text_input("Clave de Administrador:", type="password")
    if clave != st.secrets.get("admin_password", "ur5admin"):
        if clave:
            st.error("Clave incorrecta.")
        st.stop()

    t1, t2, t3, t4 = st.tabs(
        [
            "📤 Cierre y Volcado a GENERAL",
            "🏢 Reparticiones y QR",
            "⏰ Horarios Límite",
            "📋 Log Completo",
        ]
    )

    # --- TAB 1: CIERRE AUTOMÁTICO DE OLVIDOS + VOLCADO A GENERAL ---
    with t1:
        if df_reps.empty:
            st.info("Primero cargá una repartición en la pestaña 'Reparticiones y QR'.")
        else:
            rep_admin = st.selectbox(
                "Seleccionar Repartición:",
                df_reps["REPARTICION"].str.upper().str.strip().tolist(),
            )
            info_rep = df_reps[
                df_reps["REPARTICION"].str.upper().str.strip() == rep_admin
            ].iloc[0]
            url_sheet = info_rep["SHEET_URL"]
            url_webapp = info_rep["WEBAPP_URL"]

            df_log = leer_hoja_segura(url_sheet, "LOG_FICHADAS", COLS_LOG)

            # Detectar turnos abiertos que ya superaron su hora límite
            ahora = ahora_ar()
            abiertos = df_log[
                (df_log["ACCION"] == "INGRESO") & (df_log["ESTADO"] == "ABIERTO")
            ]
            vencidos = []
            for idx, r in abiertos.iterrows():
                lim_s = str(r.get("HORA_LIMITE_AUTO", "")).strip()
                if lim_s:
                    try:
                        dt_lim = datetime.strptime(lim_s, "%d/%m/%Y %H:%M")
                        if ahora >= dt_lim:
                            vencidos.append((idx, r, dt_lim))
                    except Exception:
                        pass

            if vencidos:
                st.warning(
                    f"⚠️ Hay **{len(vencidos)} efectivo(s)** que olvidaron marcar salida y ya superaron el límite del turno."
                )
                if st.button("⚡ Aplicar Cierre Automático por Límite Ahora"):
                    nuevos_egresos = []
                    for idx, r, dt_lim in vencidos:
                        dt_ing = datetime.strptime(
                            f"{r['FECHA_DECLARADA']} {r['HORA_DECLARADA']}",
                            "%d/%m/%Y %H:%M",
                        )
                        _, tol = obtener_limite_turno(df_turnos, rep_admin, dt_ing)
                        servs = calcular_servicios(dt_ing, dt_lim, tol)
                        df_log.loc[idx, "ESTADO"] = "CERRADO_AUTO_LIMITE"
                        nuevos_egresos.append(
                            {
                                "ID_REGISTRO": f"AUTO-{ahora.strftime('%Y%m%d%H%M%S')}-{str(r['DNI'])[-3:]}",
                                "TIMESTAMP_SERVIDOR": ahora.strftime("%d/%m/%Y %H:%M:%S"),
                                "REPARTICION": rep_admin,
                                "ACCION": "EGRESO",
                                "DNI": r["DNI"],
                                "APELLIDO_NOMBRES": r["APELLIDO_NOMBRES"],
                                "JERARQUIA": r["JERARQUIA"],
                                "DEPENDENCIA": r["DEPENDENCIA"],
                                "FECHA_DECLARADA": dt_lim.strftime("%d/%m/%Y"),
                                "HORA_DECLARADA": dt_lim.strftime("%H:%M"),
                                "HORA_LIMITE_AUTO": r["HORA_LIMITE_AUTO"],
                                "SERVICIOS_CALCULADOS": int(servs),
                                "ESTADO": "LISTO_VOLCADO",
                                "ORIGEN": "CIERRE_AUTO_LIMITE",
                            }
                        )
                    df_log = pd.concat(
                        [df_log, pd.DataFrame(nuevos_egresos)],
                        ignore_index=True,
                    )
                    conn.update(
                        spreadsheet=url_sheet,
                        worksheet="LOG_FICHADAS",
                        data=df_log,
                    )
                    st.success(
                        f"Se cerraron {len(vencidos)} turno(s) tomando la hora límite establecida."
                    )
                    st.rerun()

            st.divider()
            c1, c2 = st.columns(2)
            with c1:
                f_desde = st.date_input("Desde:", value=ahora.date().replace(day=1))
            with c2:
                f_hasta = st.date_input("Hasta:", value=ahora.date())

            if not df_log.empty:
                df_log["FECHA_DT"] = pd.to_datetime(
                    df_log["FECHA_DECLARADA"], format="%d/%m/%Y", errors="coerce"
                )
                mask = (
                    (df_log["ACCION"] == "EGRESO")
                    & (df_log["FECHA_DT"] >= pd.to_datetime(f_desde))
                    & (df_log["FECHA_DT"] <= pd.to_datetime(f_hasta))
                )
                df_per = df_log[mask].copy()
                if df_per.empty:
                    st.info("No hay egresos cerrados en ese rango de fechas.")
                else:
                    df_per["DNI_NORM"] = df_per["DNI"].apply(normalizar_dni)
                    df_per["SERVICIOS_CALCULADOS"] = pd.to_numeric(
                        df_per["SERVICIOS_CALCULADOS"], errors="coerce"
                    ).fillna(0)
                    resumen = (
                        df_per.groupby(
                            [
                                "DNI_NORM",
                                "APELLIDO_NOMBRES",
                                "JERARQUIA",
                                "DEPENDENCIA",
                            ],
                            as_index=False,
                        )["SERVICIOS_CALCULADOS"]
                        .sum()
                        .rename(columns={"SERVICIOS_CALCULADOS": "SERV."})
                    )
                    resumen["SERV."] = resumen["SERV."].astype(int)
                    st.dataframe(resumen, use_container_width=True)

                    if st.button(
                        "🚀 Volcar Servicios a GENERAL (Columna E)",
                        type="primary",
                        use_container_width=True,
                    ):
                        if not str(url_webapp).startswith("http"):
                            st.error("Falta cargar la WEBAPP_URL de esta repartición.")
                        else:
                            payload = {
                                "tipo": "VOLCAR_GENERAL",
                                "totales": dict(
                                    zip(resumen["DNI_NORM"], resumen["SERV."])
                                ),
                            }
                            r = requests.post(url_webapp, json=payload, timeout=20)
                            if r.status_code == 200 and r.json().get("ok"):
                                st.success(
                                    f"✅ Se actualizaron {r.json()['actualizados']} efectivos en GENERAL!E2:E. Ya podés correr finalizarMes() en tu planilla."
                                )
                            else:
                                st.error(f"Error al volcar: {r.text}")

    # --- TAB 2: GESTIÓN DE REPARTICIONES Y GENERACIÓN DE QR ---
    with t2:
        st.subheader("Reparticiones Vinculadas")
        df_reps_edit = st.data_editor(
            df_reps, num_rows="dynamic", use_container_width=True
        )
        if st.button("💾 Guardar Reparticiones"):
            conn.update(
                spreadsheet=SHEET_CONFIG_URL,
                worksheet="REPARTICIONES",
                data=df_reps_edit,
            )
            st.success("Reparticiones actualizadas.")
            st.rerun()

        st.divider()
        st.subheader("Descargar Carteles QR")
        app_url = st.text_input(
            "URL pública de tu app en Streamlit:",
            value="https://servicios-ur5.streamlit.app",
        )
        if not df_reps_edit.empty and app_url:
            sel_qr = st.selectbox(
                "Elegí objetivo para generar QR:",
                df_reps_edit["REPARTICION"].dropna().tolist(),
            )
            fila_q = df_reps_edit[df_reps_edit["REPARTICION"] == sel_qr].iloc[0]
            slug = str(sel_qr).strip().upper().replace(" ", "_")
            cod = str(fila_q.get("CODIGO", "OBJ")).strip().upper()

            u_ing = f"{app_url.rstrip('/')}/?accion=ingreso&rep={slug}"
            u_egr = f"{app_url.rstrip('/')}/?accion=egreso&rep={slug}"

            colq1, colq2 = st.columns(2)
            with colq1:
                st.markdown(f"**🟢 INGRESO — Código corto: `{cod}-1`**")
                b_ing = generar_qr_bytes(u_ing)
                st.image(b_ing, caption=u_ing)
                st.download_button(
                    "Descargar PNG Ingreso",
                    b_ing,
                    f"QR_INGRESO_{slug}.png",
                    "image/png",
                )
            with colq2:
                st.markdown(f"**🔴 EGRESO — Código corto: `{cod}-2`**")
                b_egr = generar_qr_bytes(u_egr)
                st.image(b_egr, caption=u_egr)
                st.download_button(
                    "Descargar PNG Egreso",
                    b_egr,
                    f"QR_EGRESO_{slug}.png",
                    "image/png",
                )

    # --- TAB 3: CONFIGURACIÓN DE HORARIOS LÍMITE ---
    with t3:
        st.subheader("Reglas de Turnos y Límites por Olvido")
        st.caption(
            "Días permitidos: LUN-VIE, SAB-DOM o TODOS. Si el efectivo olvida marcar egreso, se tomará HORA_FIN."
        )
        df_turnos_edit = st.data_editor(
            df_turnos, num_rows="dynamic", use_container_width=True
        )
        if st.button("💾 Guardar Reglas de Turnos"):
            conn.update(
                spreadsheet=SHEET_CONFIG_URL,
                worksheet="TURNOS",
                data=df_turnos_edit,
            )
            st.success("Reglas de turnos guardadas.")
            st.rerun()

    # --- TAB 4: LOG COMPLETO ---
    with t4:
        if not df_reps.empty:
            rep_log = st.selectbox(
                "Ver log de:",
                df_reps["REPARTICION"].str.upper().str.strip().tolist(),
                key="sel_log_tab",
            )
            u_sh = df_reps[
                df_reps["REPARTICION"].str.upper().str.strip() == rep_log
            ].iloc[0]["SHEET_URL"]
            df_l = leer_hoja_segura(u_sh, "LOG_FICHADAS", COLS_LOG)
            st.dataframe(df_l.iloc[::-1], use_container_width=True)
