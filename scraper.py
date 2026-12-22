"""Captura horaria del P2P de Binance (USDT/COP, USDT/VES) y tasa oficial BCV."""
import csv
import os
import random
import statistics
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
import urllib3
from bs4 import BeautifulSoup

CSV_FILE = "datos_p2p.csv"
TZ = ZoneInfo("America/Caracas")
BINANCE_URL = "https://p2p.binance.com/bapi/c2c/v2/friendly/c2c/adv/search"
BCV_URL = "https://www.bcv.org.ve/"
HEADERS = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
TIMEOUT = (10, 20)  # (conexión, lectura) en segundos
INTENTOS = 3

# (prefijo de columna, moneda, tradeType, monto). BUY = tú compras USDT.
MERCADOS = [
    ("cop_compra", "COP", "BUY", 100000),
    ("cop_venta", "COP", "SELL", 100000),
    ("ves_compra", "VES", "BUY", 25000),
    ("ves_venta", "VES", "SELL", 25000),
]
COLUMNAS = ["timestamp"]
for p, *_ in MERCADOS:
    COLUMNAS += [f"{p}_1", f"{p}_med5"]
COLUMNAS.append("bcv_usd_ves")
# Columnas nuevas (al final, para no romper las originales)
COLUMNAS += [f"{p}_n" for p, *_ in MERCADOS]
COLUMNAS += [f"{p}_estado" for p, *_ in MERCADOS]
COLUMNAS += ["bcv_fecha_valor", "bcv_ssl_verificado", "bcv_estado"]


def pedir(metodo, url, **kw):
    """Petición con reintentos. Devuelve (respuesta | None, estado)."""
    estado = "error"
    for i in range(INTENTOS):
        espera = 2 ** (i + 1) + random.random()
        try:
            r = requests.request(metodo, url, timeout=TIMEOUT, **kw)
            if r.status_code == 200:
                return r, "ok"
            estado = f"http_{r.status_code}"
            if r.status_code in (403, 418, 451):  # bloqueo: no insistir
                break
            if r.status_code == 429:
                ra = r.headers.get("Retry-After", "")
                if ra.isdigit():
                    if int(ra) > 60:
                        break
                    espera = int(ra)
        except requests.exceptions.SSLError:
            return None, "ssl_error"
        except requests.exceptions.Timeout:
            estado = "timeout"
        except requests.exceptions.RequestException as e:
            estado = type(e).__name__
        if i < INTENTOS - 1:
            time.sleep(espera)
    return None, estado


def consultar_binance(fiat, trade_type, monto, rows=5):
    """Devuelve (primer_precio, mediana_top5, n_anuncios, estado)."""
    payload = {"asset": "USDT", "fiat": fiat, "tradeType": trade_type,
               "transAmount": str(monto), "page": 1, "rows": rows,
               "payTypes": [], "publisherType": None}
    r, estado = pedir("POST", BINANCE_URL, json=payload, headers=HEADERS)
    if r is None:
        return None, None, 0, estado
    try:
        precios = [float(x["adv"]["price"]) for x in (r.json().get("data") or [])][:rows]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, None, 0, "respuesta_invalida"
    if not precios:
        return None, None, 0, "sin_anuncios"
    return precios[0], round(statistics.median(precios), 4), len(precios), "ok"


def consultar_bcv():
    """Devuelve (tasa, fecha_valor, ssl_verificado, estado)."""
    cabeceras = {"User-Agent": "Mozilla/5.0"}
    verificado = 1
    r, estado = pedir("GET", BCV_URL, headers=cabeceras)
    if estado == "ssl_error":
        # El BCV suele fallar la verificación. Se reintenta sin ella y queda marcado.
        verificado = 0
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        r, estado = pedir("GET", BCV_URL, headers=cabeceras, verify=False)
    if r is None:
        return None, None, verificado, estado
    soup = BeautifulSoup(r.text, "html.parser")
    try:
        texto = soup.select_one("div#dolar strong").get_text(strip=True)
        tasa = round(float(texto.replace(".", "").replace(",", ".")), 4)
    except (AttributeError, ValueError):
        return None, None, verificado, "html_cambiado"
    span = soup.select_one("span.date-display-single")
    fecha = (span.get("content") or "")[:10] if span else ""
    return tasa, fecha, verificado, "ok"


def leer_csv():
    if not os.path.isfile(CSV_FILE):
        return [], []
    with open(CSV_FILE, newline="", encoding="utf-8") as f:
        lector = csv.DictReader(f)
        return list(lector), lector.fieldnames or []


def hora_ya_capturada(filas, ahora):
    clave = ahora.strftime("%Y-%m-%d %H")
    return any(
        x.get("timestamp", "").startswith(clave)
        and all(x.get(f"{p}_med5") for p, *_ in MERCADOS)
        and x.get("bcv_usd_ves")
        for x in filas
    )


def guardar(filas, encabezado, fila):
    """Agrega la fila; si el encabezado es antiguo, migra el archivo."""
    if encabezado == COLUMNAS:
        with open(CSV_FILE, "a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, COLUMNAS).writerow(fila)
        return
    tmp = CSV_FILE + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLUMNAS, extrasaction="ignore")
        w.writeheader()
        w.writerows(filas + [fila])
    os.replace(tmp, CSV_FILE)


def main():
    ahora = datetime.now(TZ)
    filas, encabezado = leer_csv()
    if hora_ya_capturada(filas, ahora):
        print("Esta hora ya tiene un registro completo; no se hace nada.")
        return 0

    fila = {"timestamp": ahora.strftime("%Y-%m-%d %H:%M:%S")}
    for p, fiat, lado, monto in MERCADOS:
        primero, med, n, estado = consultar_binance(fiat, lado, monto)
        fila.update({f"{p}_1": primero, f"{p}_med5": med,
                     f"{p}_n": n, f"{p}_estado": estado})
        print(p, estado, med)
        time.sleep(1)
    tasa, fecha, ssl_ok, estado = consultar_bcv()
    fila.update({"bcv_usd_ves": tasa, "bcv_fecha_valor": fecha,
                 "bcv_ssl_verificado": ssl_ok, "bcv_estado": estado})
    print("bcv", estado, tasa)

    guardar(filas, encabezado, fila)
    # Falla (y GitHub avisa por correo) solo si no llegó ningún precio de Binance
    return 0 if any(fila[f"{p}_med5"] for p, *_ in MERCADOS) else 1


if __name__ == "__main__":
    sys.exit(main())
