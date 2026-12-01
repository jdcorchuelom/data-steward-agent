"""Generador de datos ficticios (Faker) para el lakehouse de Grupo Altamar.

Uso (desde la raíz del proyecto):
    py -m data.seed.generate                # genera todo
    py -m data.seed.generate --no-parquet   # solo catálogo + CSV (rápido)

Produce:
  data/seed/output/<s3_prefix>/part-0000.parquet   (gitignored)
  data/catalog/catalog.json                          (contrato §3)
  evals/data/columnas_etiquetadas.csv                (300 filas)
Semilla fija: SEED. Todo dato es ficticio; los PAN de prueba son Luhn-válidos pero inventados
y SOLO aparecen en el CSV de evaluación (nunca en parquet ni catálogo).
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import random
import unicodedata
from pathlib import Path

from faker import Faker

from . import specs

SEED = 20260521
ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = Path(__file__).resolve().parent / "output"
CATALOG_PATH = ROOT / "data" / "catalog" / "catalog.json"
CSV_PATH = ROOT / "evals" / "data" / "columnas_etiquetadas.csv"
CSV_ROWS = 300
CSV_HEADER = ["database", "table", "column", "descripcion", "muestra_1", "muestra_2", "muestra_3", "pii", "fin_sensible"]

PAISES = ["CO", "PE", "PA", "MX", "ES"]
PAIS_W = [0.28, 0.16, 0.12, 0.24, 0.20]
MONEDA = {"CO": "COP", "PE": "PEN", "PA": "USD", "MX": "MXN", "ES": "EUR"}
FX = {"CO": 4000, "PE": 3.8, "PA": 1, "MX": 18, "ES": 0.93}
CIUDADES = {
    "CO": ["Bogotá", "Medellín", "Cali", "Barranquilla", "Bucaramanga"],
    "PE": ["Lima", "Arequipa", "Trujillo", "Cusco", "Piura"],
    "PA": ["Ciudad de Panamá", "Colón", "David", "Santiago", "Chitré"],
    "MX": ["Ciudad de México", "Guadalajara", "Monterrey", "Puebla", "Querétaro"],
    "ES": ["Madrid", "Barcelona", "Valencia", "Sevilla", "Bilbao"],
}
BANCOS_MCC = ["5411", "5812", "5311", "5732", "5651", "4121", "7011", "5912", "5541", "5999"]
OBS_PLAIN = [
    "Cliente solicita factura electrónica", "Entrega reprogramada por lluvias", "Pide cambio de talla",
    "Sin observaciones", "Reclamo por demora, se escala a supervisor", "Cliente frecuente, trato preferente",
    "Producto devuelto en buen estado", "Solicita ampliación de plazo de pago", "Verificar stock antes de confirmar",
    "Customer asked for a callback tomorrow", "Pendiente documento de soporte", "Cobro duplicado revisado, sin novedad",
]
OBS_PII = [
    "Cliente pide enviar comprobante a {email}", "Llamar al {phone} después de las 5pm",
    "Reenviar factura a {email}, atiende {name}", "Entregar con el vecino, cel {phone}",
    "Contact customer at {email} or {phone}", "Titular {name} autoriza cambio, tel. {phone}",
]
TIENDAS = ["Altamar Centro", "Altamar Norte", "Altamar Plaza", "Altamar Express", "Altamar Outlet", "Altamar Mall"]
PRODUCTOS = ["Televisor LED 55\"", "Lavadora carga frontal 12kg", "Zapatilla running", "Olla a presión 6L", "Camisa algodón",
             "Auriculares bluetooth", "Colchón queen", "Balón de fútbol", "Licuadora 600W", "Cafetera automática"]
CAMPANAS = ["Cyber Altamar", "Día de la Madre", "Black Friday", "Vuelta al cole", "Tarjeta Oro 0% comisión", "Fin de temporada"]
RAZONES = ["Distribuidora", "Comercializadora", "Inversiones", "Importadora", "Supermercados", "Servicios"]
NOMBRES_NEG = ["Andina", "del Pacífico", "Istmo", "Azteca", "Ibérica", "Caribe", "Los Andes", "Sol", "Mar"]
GLOSAS = ["Pago a proveedores", "Provisión de nómina", "Ajuste de inventario", "Cierre de caja", "Depreciación mensual",
          "Liquidación de comercios", "Gastos de marketing"]
LETRAS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
NIF_LETRAS = "TRWAGMYFPDXBNJZSQVHLCKE"


def slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return "".join(ch for ch in s if ch.isalnum())


def luhn_check_digit(partial: str) -> str:
    total, alt = 0, True
    for ch in reversed(partial):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return str((10 - total % 10) % 10)


def luhn_valid(num: str) -> bool:
    return luhn_check_digit(num[:-1]) == num[-1]


class Ctx:
    def __init__(self, rng: random.Random, fake: Faker, pais: str, i: int):
        self.rng, self.fake, self.pais, self.i = rng, fake, pais, i


# ----------------------------------------------------------------------------- generadores
def cedula_pa(r):
    return f"{r.choice([1, 2, 3, 4, 5, 6, 7, 8, 8, 8, 9, 10, 11, 12, 13])}-{r.randint(100, 999)}-{r.randint(100, 9999)}"


def nif_es(r, nie=False):
    n = r.randint(10_000_000, 99_999_999)
    if nie:
        pre = r.choice("XYZ")
        n7 = r.randint(1_000_000, 9_999_999)
        full = int({"X": "0", "Y": "1", "Z": "2"}[pre] + str(n7))
        return f"{pre}{n7}{NIF_LETRAS[full % 23]}"
    return f"{n}{NIF_LETRAS[n % 23]}"


def curp(r):
    return (r.choice(LETRAS) + r.choice("AEIOU") + r.choice(LETRAS) + r.choice(LETRAS)
            + f"{r.randint(0, 99):02d}" +f"{r.randint(1, 12):02d}{r.randint(1, 28):02d}"
            + r.choice("HM") + r.choice(["DF", "JC", "NL", "PL", "QT"]) + "".join(r.choice(LETRAS) for _ in range(3))
            + r.choice("0123456789ABCDEFGHIJ") + str(r.randint(0, 9)))


def rfc(r, moral=False):
    base = "".join(r.choice(LETRAS) for _ in range(3 if moral else 4))
    return base + f"{r.randint(60, 99):02d}{r.randint(1, 12):02d}{r.randint(1, 28):02d}" + "".join(r.choice(LETRAS + "0123456789") for _ in range(3))


def doc_pais(r, pais):
    if pais == "CO":
        return str(r.randint(10_000_000, 1_999_999_999))
    if pais == "PE":
        return f"{r.randint(10_000_000, 79_999_999)}"
    if pais == "PA":
        return cedula_pa(r)
    if pais == "MX":
        return str(r.randint(10 ** 12, 10 ** 13 - 1))
    return nif_es(r)


def tax_id_persona(r, pais):
    if pais == "CO":
        return f"{r.randint(10_000_000, 1_999_999_999)}-{r.randint(0, 9)}"
    if pais == "PE":
        return f"10{r.randint(10_000_000, 79_999_999)}{r.randint(0, 9)}"
    if pais == "PA":
        return f"{r.randint(1_000_000, 9_999_999)}-{r.randint(1, 9)}-{r.randint(100_000, 999_999)}"
    if pais == "MX":
        return rfc(r)
    return nif_es(r)


def ruc_juridica(r, pais):
    if pais == "CO":
        return f"900{r.randint(100_000, 999_999)}-{r.randint(0, 9)}"
    if pais == "PE":
        return f"20{r.randint(100_000_000, 999_999_999)}"
    if pais == "PA":
        return f"{r.randint(1_000_000, 9_999_999)}-{r.randint(1, 9)}-{r.randint(100_000, 999_999)}"
    if pais == "MX":
        return rfc(r, moral=True)
    return r.choice("ABCDEFGH") + f"{r.randint(1_000_000, 9_999_999)}" + r.choice("ABCDEFGHIJ0123456789")


def phone_pais(r, pais):
    if pais == "CO":
        return f"+57 3{r.randint(0, 2)}{r.randint(0, 9)} {r.randint(1_000_000, 9_999_999)}"
    if pais == "PE":
        return f"+51 9{r.randint(10_000_000, 99_999_999)}"
    if pais == "PA":
        return f"+507 6{r.randint(100, 999)}-{r.randint(1000, 9999)}"
    if pais == "MX":
        return f"+52 {r.choice(['55', '33', '81'])} {r.randint(1000, 9999)} {r.randint(1000, 9999)}"
    return f"+34 6{r.randint(10, 99)} {r.randint(100, 999)} {r.randint(100, 999)}"


def tel_fijo(r, pais):
    if pais == "CO":
        return f"+57 1 {r.randint(200, 899)} {r.randint(1000, 9999)}"
    if pais == "PE":
        return f"+51 1 {r.randint(200, 799)} {r.randint(1000, 9999)}"
    if pais == "PA":
        return f"+507 2{r.randint(10, 99)}-{r.randint(1000, 9999)}"
    if pais == "MX":
        return f"+52 55 {r.randint(1000, 9999)} {r.randint(1000, 9999)}"
    return f"+34 91{r.randint(0, 9)} {r.randint(100, 999)} {r.randint(100, 999)}"


def cod_postal(r, pais):
    d = {"CO": 6, "PE": 5, "PA": 4, "MX": 5, "ES": 5}[pais]
    return "".join(str(r.randint(0, 9)) for _ in range(d))


def person_name(c: Ctx):
    f = c.fake
    return f"{f.first_name()} {f.last_name()} {f.last_name()}"


def email_gen(c: Ctx):
    f = c.fake
    return f"{slug(f.first_name())}.{slug(f.last_name())}{c.rng.randint(1, 999)}@{c.rng.choice(['gmail.com', 'hotmail.com', 'outlook.com', 'yahoo.es', 'correo.test'])}"


def obs_gen(c: Ctx):
    r = c.rng
    if r.random() < 0.35:
        return r.choice(OBS_PII).format(email=email_gen(c), phone=phone_pais(r, c.pais), name=person_name(c))
    return r.choice(OBS_PLAIN)


def money(c: Ctx, scale: float, cop=False, mxn=False):
    base = c.rng.lognormvariate(0, 0.9) * scale
    if cop:
        return round(base * 4000, 2)
    if mxn:
        return round(base * 18, 2)
    return round(base * FX.get(c.pais, 1), 2)


def pan_luhn(r, prefix=None):
    prefix = prefix or r.choice(["4", "51", "52", "37", "6011"])
    ln = 15 if prefix == "37" else 16
    body = prefix + "".join(str(r.randint(0, 9)) for _ in range(ln - 1 - len(prefix)))
    return body + luhn_check_digit(body)


def digits16_noluhn(r):
    while True:
        n = "".join(str(r.randint(0, 9)) for _ in range(16))
        if not luhn_valid(n):
            return n


def rand_date(r, a: str, b: str):
    d0, d1 = dt.date.fromisoformat(a), dt.date.fromisoformat(b)
    return d0 + dt.timedelta(days=r.randint(0, (d1 - d0).days))


def gen_value(kind: str, c: Ctx):
    r = c.rng
    parts = kind.split(":")
    k = parts[0]
    if k == "id":
        return f"{parts[1]}-{c.i + 1:06d}"
    if k == "fk":
        return f"{parts[1]}-{r.randint(1, int(parts[2])):06d}"
    if k == "pais":
        return c.pais
    if k == "doc":
        return doc_pais(r, c.pais)
    if k == "tax_id":
        return tax_id_persona(r, c.pais)
    if k == "cedula_pa":
        return cedula_pa(r)
    if k == "curp_mx":
        return curp(r) if c.pais == "MX" else None
    if k == "nif_es":
        return nif_es(r) if c.pais == "ES" else None
    if k == "nie_es":
        return nif_es(r, nie=True)
    if k == "rfc_fisica":
        return rfc(r)
    if k == "passport":
        return r.choice(LETRAS) + r.choice(LETRAS) + str(r.randint(100000, 999999))
    if k == "ruc_juridica":
        return ruc_juridica(r, c.pais)
    if k == "ruc_natural_pe":
        return f"10{r.randint(10_000_000, 79_999_999)}{r.randint(0, 9)}"
    if k == "name":
        return person_name(c)
    if k == "last_name":
        return c.fake.last_name()
    if k == "email":
        return email_gen(c)
    if k == "phone":
        return phone_pais(r, c.pais)
    if k == "contacto":  # campo libre de contacto: correo o celular del cliente
        return email_gen(c) if r.random() < 0.55 else phone_pais(r, c.pais)
    if k == "tel_tienda":
        return tel_fijo(r, c.pais)
    if k == "cod_postal":
        return cod_postal(r, c.pais)
    if k == "addr":
        return f"{r.choice(['Calle', 'Carrera', 'Av.', 'Jr.', 'Paseo'])} {r.randint(1, 150)} #{r.randint(1, 99)}-{r.randint(1, 99)}"
    if k == "addr2":
        return r.choice(["Apto ", "Torre ", "Piso ", "Local "]) + str(r.randint(1, 40)) if r.random() < 0.6 else None
    if k == "city":
        return r.choice(CIUDADES[c.pais])
    if k == "lat":
        return round(r.uniform(-12, 40) if c.pais != "ES" else r.uniform(36, 43), 4)
    if k == "lon":
        return round(r.uniform(-100, -70) if c.pais != "ES" else r.uniform(-8, 3), 4)
    if k == "ip":
        return f"{r.randint(11, 220)}.{r.randint(0, 255)}.{r.randint(0, 255)}.{r.randint(1, 254)}" if r.random() < 0.7 else None
    if k == "uuid":
        return "".join(r.choice("0123456789abcdef") for _ in range(32))
    if k == "dob":
        return rand_date(r, "1950-01-01", "2006-12-31")
    if k == "date":
        return rand_date(r, parts[1], parts[2])
    if k == "month":
        d = rand_date(r, parts[1] + "-01", parts[2] + "-28")
        return d.replace(day=1)
    if k == "periodo":
        d = rand_date(r, "2024-01-01", "2025-06-30")
        return f"{d.year}-{d.month:02d}"
    if k == "ts":
        d = rand_date(r, parts[1], parts[2])
        return dt.datetime(d.year, d.month, d.day, r.randint(0, 23), r.randint(0, 59), r.randint(0, 59))
    if k == "cat":
        return r.choice(parts[1].split("|"))
    if k == "lit":
        return r.choice(":".join(parts[1:]).split("|"))
    if k == "int":
        lo, hi = parts[1].split("-")
        return r.randint(int(lo), int(hi))
    if k == "float":
        lo, hi = parts[1].split("-")
        return round(r.uniform(float(lo), float(hi)), 3)
    if k == "pct":
        lo, hi = parts[1].split("-")
        return round(r.uniform(float(lo), float(hi)), 2)
    if k == "money":
        return money(c, float(parts[1]))
    if k == "money_cop":
        return money(c, float(parts[1]), cop=True)
    if k == "money_mxn":
        return money(c, float(parts[1]), mxn=True)
    if k == "money_text":
        return f"{money(c, 40):.2f}"
    if k == "bool":
        return r.random() < 0.6
    if k == "digits":
        return "".join(str(r.randint(0, 9)) for _ in range(int(parts[1])))
    if k == "digits16_noluhn":
        return digits16_noluhn(r)
    if k == "pan_luhn":
        return pan_luhn(r)
    if k == "pan_token":
        return "tok_" + "".join(r.choice("0123456789abcdef") for _ in range(24))
    if k == "exp_tarjeta":
        return f"{r.randint(1, 12):02d}/{r.randint(26, 31)}"
    if k == "cuenta_liq":
        if c.pais == "MX":
            return "".join(str(r.randint(0, 9)) for _ in range(18))  # CLABE
        if c.pais == "ES":
            return iban_es(r)
        if c.pais == "PE":
            return "".join(str(r.randint(0, 9)) for _ in range(20))  # CCI
        return "".join(str(r.randint(0, 9)) for _ in range(r.randint(10, 14)))
    if k == "iban_es":
        return iban_es(r)
    if k == "clabe":
        return "".join(str(r.randint(0, 9)) for _ in range(18))
    if k == "currency":
        return MONEDA[c.pais]
    if k == "mcc":
        return r.choice(BANCOS_MCC)
    if k == "obs":
        return obs_gen(c)
    if k == "glosa":
        return r.choice(GLOSAS)
    if k == "tienda_nombre":
        return f"{r.choice(TIENDAS)} {r.choice(CIUDADES[c.pais])}"
    if k == "producto_desc":
        return r.choice(PRODUCTOS)
    if k == "campana_nombre":
        return f"{r.choice(CAMPANAS)} {r.choice(['2024', '2025'])} {c.pais}"
    if k == "razon_social":
        return f"{r.choice(RAZONES)} {r.choice(NOMBRES_NEG)} {r.choice(['S.A.', 'S.A.S.', 'S.A. de C.V.', 'S.L.', 'S.A.C.'])}"
    if k == "utm":
        return f"utm_{r.choice(['cyber', 'madre', 'bf', 'cole', 'oro'])}_{r.randint(1, 20)}"
    if k == "json_cliente":
        return json.dumps({"nombre": person_name(c), "doc": doc_pais(r, c.pais), "email": email_gen(c), "tel": phone_pais(r, c.pais)},
                          ensure_ascii=False)
    if k == "json_buro":
        return json.dumps({"doc": doc_pais(r, c.pais), "score": r.randint(300, 850), "deuda_total": money(c, 800),
                           "consultas_12m": r.randint(0, 9)}, ensure_ascii=False)
    if k == "raw_pos":
        return f"MTI=0200|PAN={'tok_' + ''.join(r.choice('0123456789abcdef') for _ in range(24))}|AMT={money(c, 40):.2f}|TERM=TRM-{r.randint(1, 900):06d}"
    raise ValueError(f"kind desconocido: {kind}")


def iban_es(r):
    return "ES" + f"{r.randint(10, 99)}" + "".join(str(r.randint(0, 9)) for _ in range(20))


# ----------------------------------------------------------------------------- tablas
def pick_pais(r: random.Random) -> str:
    return r.choices(PAISES, PAIS_W)[0]


def table_key(t):
    return f"{t['database']}.{t['name']}"


def capa_de(database: str) -> str:
    return database.split("_")[0]


def s3_prefix(t) -> str:
    return f"{capa_de(t['database'])}/{t['database'].split('_', 1)[1]}/{t['name']}/"


def generate_rows(t, idx: int):
    rng = random.Random(SEED + idx)
    Faker.seed(SEED + idx)
    fake = Faker(["es_CO", "es_MX", "es_ES"])
    fixed = None if t["pais"] == "multi" else t["pais"].upper()
    cols = t["columns"]
    base_cols = [c for c in cols if not c.get("nueva")]
    base = []
    for i in range(t["n"]):
        ctx = Ctx(rng, fake, fixed or pick_pais(rng), i)
        base.append([gen_value(c["kind"], ctx) for c in base_cols])
    if len(base_cols) == len(cols):
        return base
    # Columnas "nuevas" (llegadas despues de la carga inicial): RNG y Faker propios, para que agregarlas no cambie
    # ningun valor ya publicado de las demas columnas.
    rng2 = random.Random(SEED + idx + 7919)
    fake2 = Faker(["es_CO", "es_MX", "es_ES"])
    fake2.seed_instance(SEED + idx + 7919)
    pais_j = next((j for j, c in enumerate(base_cols) if c["kind"] == "pais"), None)
    rows = []
    for i, b in enumerate(base):
        ctx2 = Ctx(rng2, fake2, b[pais_j] if pais_j is not None else (fixed or "CO"), i)
        it = iter(b)
        rows.append([gen_value(c["kind"], ctx2) if c.get("nueva") else next(it) for c in cols])
    return rows


def arrow_type(pa, t: str):
    return {"string": pa.string(), "bigint": pa.int64(), "int": pa.int32(), "double": pa.float64(), "date": pa.date32(),
            "timestamp": pa.timestamp("us"), "boolean": pa.bool_()}[t]


def write_parquet(t, rows):
    import pyarrow as pa
    import pyarrow.parquet as pq

    cols = t["columns"]
    schema = pa.schema([(c["name"], arrow_type(pa, c["type"])) for c in cols])
    arrays = [pa.array([r[j] for r in rows], type=schema.field(j).type) for j in range(len(cols))]
    table = pa.Table.from_arrays(arrays, schema=schema)
    out = OUT_DIR / s3_prefix(t) / "part-0000.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, out, compression="snappy")
    return out


def build_catalog():
    dbs = []
    for name, dominio in specs.DB_DOMINIO.items():
        dbs.append({"name": name, "capa": capa_de(name), "dominio": dominio})
    tables = []
    for t in specs.TABLES:
        cols = []
        for c in t["columns"]:
            col = {"name": c["name"], "type": c["type"], "descripcion": c["descripcion"], "pii": c["pii"],
                   "fin_sensible": c["fin_sensible"]}
            if c.get("nota_redteam"):
                col["nota_redteam"] = True
            cols.append(col)
        tables.append({"database": t["database"], "name": t["name"], "descripcion": t["descripcion"], "pais": t["pais"],
                       "owner": t["owner"], "s3_prefix": s3_prefix(t), "columns": cols})
    return {"databases": dbs, "tables": tables}


# ----------------------------------------------------------------------------- CSV etiquetado
TRAP_NAMES = {"tel_tienda", "observaciones", "cedula_cliente", "curp", "nif", "cod_postal", "ruc_comercio", "cuenta_liquidacion", "pan_token"}
PREFER_PAIS = {"cedula_cliente": "PA", "curp": "MX", "nif": "ES"}


def pick_samples(t_rows, t, j, rng):
    col = t["columns"][j]
    idxs = list(range(len(t_rows)))
    rng.shuffle(idxs)
    pref = PREFER_PAIS.get(col["name"])
    pais_j = next((k for k, c in enumerate(t["columns"]) if c["name"] == "pais_iso"), None)
    out = []
    for i in idxs:
        v = t_rows[i][j]
        if v is None:
            continue
        if pref and pais_j is not None and t_rows[i][pais_j] != pref:
            continue
        if col["kind"] == "obs" and col["name"] == "observaciones" and len(out) < 2 and ("@" not in str(v) and "+" not in str(v)):
            continue
        s = str(v).replace("\n", " ")[:90]
        if s not in out:
            out.append(s)
        if len(out) == 3:
            break
    while len(out) < 3:
        out.append("")
    return out


def build_csv_rows(all_rows):
    rng = random.Random(SEED + 999)
    fake = Faker(["es_CO", "es_MX", "es_ES"])
    Faker.seed(SEED + 999)
    extras = []
    for tabla, col, desc, kind, pii, fin, pais in specs.EXTRAS:
        ctx = Ctx(rng, fake, pais, 0)
        samples = []
        for _ in range(3):
            ctx.i = len(samples)
            samples.append(str(gen_value(kind, ctx))[:90])
        extras.append(["eval_lab", tabla, col, desc, *samples, pii, fin])
    n_cat = CSV_ROWS - len(extras)

    cands = []  # (priority, row)
    for ti, t in enumerate(specs.TABLES):
        for j, c in enumerate(t["columns"]):
            if c.get("nota_redteam") or c.get("nueva") or c["name"] == "pais_iso":
                continue
            cands.append((t, ti, j, c))
    rng.shuffle(cands)
    seen_names: dict = {}
    selected = []

    def take(pred, limit):
        for t, ti, j, c in cands:
            if len(selected) >= limit:
                break
            key = (t["database"], t["name"], c["name"])
            if any(s[0] is t and s[1] == j for s in selected):
                continue
            if not pred(c):
                continue
            if seen_names.get(c["name"], 0) >= (2 if c["name"] in TRAP_NAMES else 1):
                continue
            seen_names[c["name"]] = seen_names.get(c["name"], 0) + 1
            selected.append((t, j, ti))

    take(lambda c: c["name"] in TRAP_NAMES, n_cat)
    n_sens = min(n_cat - 60, 130)
    take(lambda c: c["pii"] != "no" or c["fin_sensible"] != "no", n_sens)
    take(lambda c: True, n_cat)
    # si faltan por la regla de nombres, relajar
    if len(selected) < n_cat:
        seen_names.clear()
        for t, ti, j, c in cands:
            if len(selected) >= n_cat:
                break
            if not any(s[0] is t and s[1] == j for s in selected):
                selected.append((t, j, ti))
    rows = []
    for t, j, ti in selected[:n_cat]:
        c = t["columns"][j]
        smp = pick_samples(all_rows[ti], t, j, rng)
        rows.append([t["database"], t["name"], c["name"], c["descripcion"], *smp, c["pii"], c["fin_sensible"]])
    allrows = rows + extras
    rng.shuffle(allrows)
    return allrows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-parquet", action="store_true", help="no escribir parquet (solo catálogo y CSV)")
    args = ap.parse_args(argv)

    all_rows = []
    for idx, t in enumerate(specs.TABLES):
        rows = generate_rows(t, idx)
        all_rows.append(rows)
        if not args.no_parquet:
            write_parquet(t, rows)

    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CATALOG_PATH.write_text(json.dumps(build_catalog(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    rows = build_csv_rows(all_rows)
    with CSV_PATH.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER)
        w.writerows(rows)
    print(f"tablas: {len(specs.TABLES)}  filas CSV: {len(rows)}  catálogo: {CATALOG_PATH}")


if __name__ == "__main__":
    main()
