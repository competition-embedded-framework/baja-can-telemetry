#!/usr/bin/env python3
"""host_check.py -- confere no PC, antes de gravar, o que o firmware vai pôr no barramento.

Uso:  python host_check.py [caminho do baja.dbc]   (precisa de: pip install cantools)

1. Lê a tabela da placa B direto do test_node.h (TN_B_TABLE) e do TN_A_ID.
2. Simula 10 s da agenda da placa B (mesma regra do tick_b: ms % período == fase) e confere:
   - nunca dois quadros da B no mesmo milissegundo (a bxCAN tem 3 caixas de saída);
   - a taxa de cada ID e o total (> 100 quadros/s, como pede o handoff);
   - a carga no barramento a 500 kbit/s.
3. Monta os quadros como o firmware (float32 LE nos bytes 0-3, contador u32 LE nos 4-7, DLC 8)
   e decodifica com o baja.dbc (o mesmo do Pi): o valor decodificado tem de ser o de base.
4. Confere que o ID da placa A NÃO está no DBC (o agente ignora IDs fora do DBC).
"""
import os, re, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DBC = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "..", "baja.dbc")   # car/baja.dbc

hdr = open(os.path.join(HERE, "Core", "Inc", "test_node.h"), encoding="utf-8").read()
a_id = int(re.search(r"#define TN_A_ID\s+(0x[0-9A-Fa-f]+)u", hdr).group(1), 16)
rows = re.findall(r"\{\s*(\d+)u,\s*(\d+)u,\s*(\d+)u,\s*([-0-9.]+)f\s*\}", hdr)
table = [(int(i), int(p), int(f), float(v)) for i, p, f, v in rows]
assert len(table) == 5, f"esperava 5 linhas em TN_B_TABLE, achei {len(table)}"

ok = True
def check(cond, msg):
    global ok
    print(("  ok   " if cond else "  FALHA ") + msg)
    ok = ok and cond

print("1) tabela da placa B:", table, f"| placa A: ID 0x{a_id:03X}")

print("2) agenda simulada (10 s):")
per_ms = {}
count = {i: 0 for i, *_ in table}
for ms in range(10_000):
    due = [i for i, p, f, _ in table if ms % p == f]
    per_ms[ms] = len(due)
    for i in due:
        count[i] += 1
check(max(per_ms.values()) <= 1, f"no máximo {max(per_ms.values())} quadro(s) da B por ms")
for i, p, f, _ in table:
    check(f < p, f"ID {i}: fase {f} < período {p}; taxa {count[i]/10:.1f} Hz")
total_b = sum(count.values()) / 10
check(total_b > 100, f"placa B: {total_b:.0f} quadros/s (> 100)")
bits = 135                     # pior caso de um quadro padrão com 8 bytes e bit stuffing
load = (total_b + 100) * bits / 500_000
print(f"  info carga no barramento (B + A a 100 Hz, pior caso {bits} bits/quadro): {load*100:.1f} %")
print(f"  info atraso máximo que um quadro da B em curso impõe à A: {bits*2/1000:.2f} ms")

print("3) decodificação com", DBC)
try:
    import cantools
except ImportError:
    print("  FALHA cantools não instalado (pip install cantools)"); sys.exit(1)
db = cantools.database.load_file(DBC)
for i, p, f, base in table:
    msg = db.get_message_by_frame_id(i)
    for ctr in (0, 1, 0xFFFFFFFF):
        data = struct.pack("<fI", base, ctr)
        dec = db.decode_message(i, data)
        val = list(dec.values())[0]
        check(len(data) == msg.length == 8 and abs(val - base) < 1e-3,
              f"{msg.name} ctr={ctr}: decodifica {list(dec.keys())[0]}={val} (base {base})")
    c = struct.unpack("<I", struct.pack("<fI", base, 12345)[4:])[0]
    check(c == 12345, f"{msg.name}: contador lido dos bytes 4-7 = {c}")
step = struct.pack("<fI", 6000.0, 7)
check(abs(list(db.decode_message(0, step).values())[0] - 6000.0) < 1e-3, "STEP: rpm 6000 decodifica certo")

print("4) ID da placa A fora do DBC:")
ids = {m.frame_id for m in db.messages}
check(a_id not in ids, f"0x{a_id:03X} não está no DBC (IDs do DBC: {sorted(ids)})")
check(all(a_id > i for i in ids), "A tem prioridade MENOR que todos os IDs do DBC (limitação conhecida)")

print("\nRESULTADO:", "tudo ok" if ok else "HÁ FALHAS")
sys.exit(0 if ok else 1)
