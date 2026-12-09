#!/usr/bin/env python3
"""
Jornal Cirúrgico Diário
-----------------------
Todo dia: descobre o tema da semana -> busca artigos recentes no PubMed ->
o Claude escolhe o melhor e escreve um resumo curto em português ->
envia para o WhatsApp via CallMeBot -> guarda no histórico.

Uso:
  python bot.py                 # fluxo completo (espera até o horário e envia)
  python bot.py --agora         # envia já, sem esperar o horário
  python bot.py --teste         # não envia nem grava nada; só mostra a mensagem
  python bot.py --data 2026-12-14 --teste   # simula outro dia (útil p/ ver o tema)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import yaml

RAIZ = Path(__file__).resolve().parent
ARQ_CONFIG = RAIZ / "config.yaml"
ARQ_HISTORICO = RAIZ / "historico" / "enviados.json"
PASTA_EDICOES = RAIZ / "edicoes"

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
CALLMEBOT = "https://api.callmebot.com/whatsapp.php"
LIMITE_URL = 1000  # tamanho máximo do texto já codificado na URL; acima disso o CallMeBot corta a mensagem

DIAS_SEMANA = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
DIAS_CONFIG = {"seg": 0, "ter": 1, "qua": 2, "qui": 3, "sex": 4, "sab": 5, "sáb": 5, "dom": 6}


def log(msg: str) -> None:
    print(f"[{dt.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


# ------------------------------------------------------------------ config / histórico

def carregar_config() -> dict:
    with open(ARQ_CONFIG, encoding="utf-8") as f:
        return yaml.safe_load(f)


def carregar_historico() -> list[dict]:
    if ARQ_HISTORICO.exists():
        return json.loads(ARQ_HISTORICO.read_text(encoding="utf-8"))
    return []


def salvar_historico(hist: list[dict]) -> None:
    ARQ_HISTORICO.parent.mkdir(parents=True, exist_ok=True)
    ARQ_HISTORICO.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")


def tema_do_dia(cfg: dict, hoje: dt.date) -> tuple[dict, int, dict]:
    """Retorna (tema atual, número da semana a partir de 1, tema da próxima semana)."""
    inicio = dt.date.fromisoformat(str(cfg["data_inicio"]))
    inicio = inicio - dt.timedelta(days=inicio.weekday())  # alinha na segunda-feira
    semanas = (hoje - inicio).days // 7
    temas = cfg["temas"]
    return temas[semanas % len(temas)], semanas + 1, temas[(semanas + 1) % len(temas)]


# ------------------------------------------------------------------ PubMed

def _ncbi_params(extra: dict) -> dict:
    p = {"tool": "jornal-cirurgico", "email": os.getenv("NCBI_EMAIL", "")}
    if os.getenv("NCBI_API_KEY"):
        p["api_key"] = os.environ["NCBI_API_KEY"]
    p.update(extra)
    return {k: v for k, v in p.items() if v}


def _get(url: str, params: dict, tentativas: int = 4, timeout: int = 60) -> requests.Response:
    erro = None
    for i in range(tentativas):
        try:
            r = requests.get(url, params=params, timeout=timeout)
            if r.status_code == 200:
                return r
            erro = f"HTTP {r.status_code}: {r.text[:200]}"
        except requests.RequestException as e:
            erro = str(e)
        time.sleep(3 * (i + 1))
    raise RuntimeError(f"Falha ao acessar {url}: {erro}")


def montar_query(termos: str, revistas: list[str] | None) -> str:
    termos = " ".join(termos.split())
    q = f"({termos})"
    if revistas:
        q += " AND (" + " OR ".join(f'"{r}"[ta]' for r in revistas) + ")"
    # tira o que não é útil para atualização clínica
    q += " NOT (letter[pt] OR comment[pt] OR editorial[pt] OR erratum[pt] OR case reports[pt] OR retracted publication[pt])"
    q += " AND (english[la] OR portuguese[la])"
    return q


def buscar_pmids(query: str, dias: int, maximo: int) -> list[str]:
    r = _get(f"{EUTILS}/esearch.fcgi", _ncbi_params({
        "db": "pubmed", "term": query, "retmode": "json", "retmax": maximo,
        "sort": "relevance", "datetype": "edat", "reldate": dias,
    }))
    return r.json()["esearchresult"].get("idlist", [])


def _texto(el) -> str:
    return "".join(el.itertext()).strip() if el is not None else ""


def parse_pubmed_xml(xml_txt: str) -> list[dict]:
    raiz = ET.fromstring(xml_txt)
    artigos = []
    for art in raiz.findall(".//PubmedArticle"):
        cit = art.find("MedlineCitation")
        a = cit.find("Article")
        pmid = _texto(cit.find("PMID"))
        partes = []
        for ab in a.findall("Abstract/AbstractText"):
            rot = ab.get("Label")
            txt = _texto(ab)
            partes.append(f"{rot}: {txt}" if rot else txt)
        ids = {i.get("IdType"): _texto(i) for i in art.findall("PubmedData/ArticleIdList/ArticleId")}
        ano = _texto(a.find("Journal/JournalIssue/PubDate/Year")) or _texto(
            a.find("Journal/JournalIssue/PubDate/MedlineDate"))[:4]
        autores = a.findall("AuthorList/Author")
        primeiro = _texto(autores[0].find("LastName")) if autores else ""
        afil = " | ".join(_texto(x) for x in a.findall("AuthorList/Author/AffiliationInfo/Affiliation"))
        artigos.append({
            "pmid": pmid,
            "titulo": _texto(a.find("ArticleTitle")),
            "resumo": "\n".join(partes),
            "revista": _texto(a.find("Journal/ISOAbbreviation")) or _texto(a.find("Journal/Title")),
            "ano": ano,
            "primeiro_autor": primeiro + (" et al." if len(autores) > 1 else ""),
            "tipos": [_texto(p) for p in a.findall("PublicationTypeList/PublicationType")],
            "doi": ids.get("doi", ""),
            "pmc": ids.get("pmc", ""),
            "afiliacoes": afil,
        })
    return artigos


def detalhar(pmids: list[str]) -> list[dict]:
    if not pmids:
        return []
    r = _get(f"{EUTILS}/efetch.fcgi", _ncbi_params({
        "db": "pubmed", "id": ",".join(pmids), "retmode": "xml",
    }))
    return parse_pubmed_xml(r.text)


PESOS = [
    (r"randomi[sz]ed|randomised|\bRCT\b", 6),
    (r"meta-analys|metaanalys|network meta", 6),
    (r"guideline|consensus|recommendation", 5),
    (r"systematic review", 4),
    (r"multicent|multi-cent|nationwide|international|registry", 3),
    (r"prospective", 2),
    (r"propensity", 1),
]


def centro_de_referencia(art: dict, cfg: dict) -> str:
    """Nome do primeiro centro de referência encontrado nas afiliações dos autores ("" se nenhum)."""
    afil = unicodedata.normalize("NFC", art.get("afiliacoes", "")).lower()
    for trecho, nome in cfg.get("centros_referencia", []):
        if unicodedata.normalize("NFC", trecho).lower() in afil:
            return nome
    return ""


def pontuar(art: dict) -> int:
    base = (art["titulo"] + " " + " ".join(art["tipos"])).lower()
    pts = sum(p for rx, p in PESOS if re.search(rx, base, re.I))
    if len(art["resumo"]) < 400:
        pts -= 5
    if re.search(r"visual abstract|^erratum|^correction", art["titulo"], re.I):
        pts -= 20  # duplicatas de outro artigo
    if re.search(r"post[ -]hoc|secondary analysis|subgroup analysis|exploratory analysis", art["titulo"], re.I):
        pts -= 4  # análise secundária vale menos que o resultado principal
    if "Review" in art["tipos"] and "Systematic Review" not in art["tipos"]:
        pts -= 1  # revisão narrativa vale menos que estudo original/sistemático
    if art.get("centro"):
        pts += 3  # autores de centro de referência
    return pts


def todas_revistas(cfg: dict) -> list[str]:
    rev = cfg["revistas"]
    if isinstance(rev, list):  # formato antigo
        return rev
    return [r for grupo in rev.values() for r in grupo]


def coletar_candidatos(cfg: dict, tema: dict, ja_enviados: set[str], revistas: list[str],
                       dias: int, ampliar: bool = True, minimo: int = 8) -> list[dict]:
    tentativas = [(dias, revistas)]
    if ampliar:
        tentativas += [(dias * 2, revistas), (dias * 4, revistas)]  # amplia o período, nunca a lista de revistas
    pmids: list[str] = []
    for d, rv in tentativas:
        q = montar_query(tema["termos"], rv)
        pmids = [p for p in buscar_pmids(q, d, cfg["max_candidatos_pubmed"]) if p not in ja_enviados]
        log(f"PubMed ({d} dias, {len(rv) if rv else 'todas as'} revistas): {len(pmids)} novos")
        if len(pmids) >= minimo:
            break
    arts = []
    for i in range(0, len(pmids), 40):  # efetch em lotes
        arts += detalhar(pmids[i:i + 40])
        time.sleep(0.4)
    arts = [a for a in arts if a["resumo"]]
    for a in arts:
        a["centro"] = centro_de_referencia(a, cfg)
    arts.sort(key=pontuar, reverse=True)
    return arts[: cfg["max_candidatos_para_claude"]]


# ------------------------------------------------------------------ Claude

PROMPT_SISTEMA = """Você é o editor-chefe de um "jornal científico" pessoal, diário, para um cirurgião.
Leitor: {leitor}. {perfil}

Tarefa: dentre os artigos candidatos, escolha UM — o que mais vale a leitura de hoje para esse cirurgião,
considerando nesta ordem: (1) potencial de mudar ou confirmar a prática cirúrgica, (2) força da evidência
(ensaio randomizado, metanálise, diretriz, grande coorte multicêntrica), (3) revista e novidade.
Prefira o resultado PRINCIPAL de ensaios e metanálises a análises secundárias, post hoc ou de subgrupo.
Evite artigos de ciência básica sem aplicação clínica próxima.

Depois escreva, em português do Brasil, linguagem de médico para médico, sem sensacionalismo:
- "titulo_pt": tradução fiel e enxuta do título (máx. 15 palavras)
- "desenho": tipo de estudo e tamanho, bem curto, ex.: "ECR multicêntrico, n=412" ou "Metanálise, 18 estudos" (máx. 45 caracteres)
- "resumo": 2 frases curtas com o principal resultado e números-chave (máx. 280 caracteres no total)
- "pratica": 1 frase — o que isso muda ou reforça na prática, ou por que ainda não muda (máx. 160 caracteres)
A mensagem vai para o WhatsApp: seja conciso.

Use SOMENTE informações presentes no resumo fornecido; não invente números.
Responda apenas com um JSON: {{"pmid": "...", "titulo_pt": "...", "desenho": "...", "resumo": "...", "pratica": "..."}}"""


def escolher_e_resumir(cfg: dict, tema: dict, candidatos: list[dict]) -> dict:
    import anthropic

    blocos = []
    for a in candidatos:
        blocos.append(
            f"<artigo pmid=\"{a['pmid']}\">\nTítulo: {a['titulo']}\nRevista: {a['revista']} ({a['ano']})\n"
            f"Tipos: {', '.join(a['tipos'])}\n"
            + (f"Centro de referência entre os autores: {a['centro']}\n" if a.get("centro") else "")
            + f"Resumo:\n{a['resumo'][:3500]}\n</artigo>"
        )
    usuario = f"Tema da semana: {tema['nome']}\n\nCandidatos:\n\n" + "\n\n".join(blocos)

    cliente = anthropic.Anthropic()
    resp = cliente.messages.create(
        model=cfg["modelo_claude"],
        max_tokens=1200,
        system=PROMPT_SISTEMA.format(leitor=cfg["leitor"], perfil=" ".join(cfg["perfil_leitor"].split())),
        messages=[{"role": "user", "content": usuario}],
    )
    texto = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    m = re.search(r"\{.*\}", texto, re.S)
    if not m:
        raise RuntimeError(f"Resposta do Claude sem JSON: {texto[:300]}")
    dados = json.loads(m.group(0))
    ids = {a["pmid"]: a for a in candidatos}
    if str(dados.get("pmid")) not in ids:
        log("Aviso: Claude retornou PMID fora da lista; usando o candidato mais bem pontuado.")
        dados["pmid"] = candidatos[0]["pmid"]
    dados["artigo"] = ids[str(dados["pmid"])]
    return dados


# ------------------------------------------------------------------ mensagem / envio

def link_artigo(art: dict) -> str:
    if art.get("doi"):
        # parênteses e colchetes quebram o link no WhatsApp; codificamos esses caracteres
        return "https://doi.org/" + urllib.parse.quote(art["doi"], safe="/.-_:;")
    return f"https://pubmed.ncbi.nlm.nih.gov/{art['pmid']}/"


def _tamanho_url(msg: str) -> int:
    return len(urllib.parse.quote(msg, safe=""))


def montar_mensagem(ed: dict, tema: dict, semana: int, hoje: dt.date, prox_tema: dict) -> str:
    """Mensagem curta, com o link logo no começo (o CallMeBot corta mensagens longas)."""
    art = ed["artigo"]

    def compor(resumo: str, pratica: str) -> str:
        linhas = [
            f"📰 *Jornal Cirúrgico* · {DIAS_SEMANA[hoje.weekday()]}, {hoje.strftime('%d/%m')} · *{tema['nome']}*"
            + (" · 🇧🇷 Edição Brasil" if ed.get("edicao_brasil") else ""),
            "",
            f"*{ed['titulo_pt'].strip()}*",
            f"_{art['revista']} · {art['ano']} · {ed['desenho'].strip()}_",
        ]
        if art.get("centro"):
            linhas.append(f"🏥 {art['centro']}")
        linhas += [
            f"🔗 {link_artigo(art)}",
            "",
            resumo,
            "",
            f"💡 *Na prática:* {pratica}",
        ]
        if art.get("pmc"):
            linhas.append(f"📄 Grátis: https://pmc.ncbi.nlm.nih.gov/articles/{art['pmc']}/")
        if hoje.weekday() == 6:
            linhas.append(f"🔜 Próxima semana: *{prox_tema['nome']}*")
        return "\n".join(linhas)

    resumo, pratica = ed["resumo"].strip(), ed["pratica"].strip()
    msg = compor(resumo, pratica)
    # encurta resumo (e, se preciso, a frase prática) até caber no limite seguro do CallMeBot
    while _tamanho_url(msg) > LIMITE_URL and len(resumo) > 100:
        resumo = resumo[: int(len(resumo) * 0.9)].rsplit(" ", 1)[0].rstrip(",;:") + "..."
        msg = compor(resumo, pratica)
    while _tamanho_url(msg) > LIMITE_URL and len(pratica) > 60:
        pratica = pratica[: int(len(pratica) * 0.9)].rsplit(" ", 1)[0].rstrip(",;:") + "..."
        msg = compor(resumo, pratica)
    return msg


def destinatarios() -> list[tuple[str, str, str]]:
    """Lê a lista de quem recebe.

    Secret CALLMEBOT_DESTINATARIOS: uma pessoa por linha, no formato  Nome;+55DDDnumero;apikey
    (também aceita os secrets antigos CALLMEBOT_PHONE + CALLMEBOT_APIKEY para uma pessoa só).
    """
    lista = []
    for linha in os.getenv("CALLMEBOT_DESTINATARIOS", "").replace(",", "\n").splitlines():
        partes = [p.strip() for p in linha.split(";")]
        if len(partes) == 3 and all(partes):
            lista.append((partes[0], partes[1], partes[2]))
        elif linha.strip():
            log(f"Aviso: linha ignorada em CALLMEBOT_DESTINATARIOS (formato Nome;telefone;apikey): {partes[0]}")
    if os.getenv("CALLMEBOT_PHONE") and os.getenv("CALLMEBOT_APIKEY"):
        fone = os.environ["CALLMEBOT_PHONE"].strip()
        if fone not in {f for _, f, _ in lista}:
            lista.insert(0, ("Principal", fone, os.environ["CALLMEBOT_APIKEY"].strip()))
    return lista


def enviar_whatsapp(texto: str, fone: str, chave: str) -> None:
    ultimo = ""
    for i in range(3):
        try:
            r = requests.get(CALLMEBOT, params={"phone": fone, "apikey": chave, "text": texto}, timeout=90)
            # O CallMeBot devolve o próprio texto enviado no corpo; tiramos isso antes de procurar erros.
            corpo = " ".join(re.sub(r"<[^>]+>", " ", r.text).split())
            status = re.sub(r"Text to send:.*?(?=(Message queued|Message sent|ERROR|Error|APIKey|$))", "", corpo, flags=re.S)
            status = status.replace(fone, "***")
            ultimo = f"HTTP {r.status_code}: {status[-300:]}"
            erro = re.search(r"apikey is invalid|invalid apikey|not valid|\berror\b|not allowed|blocked|wait \d+",
                             status, re.I)
            if 200 <= r.status_code < 300 and not erro:
                return
        except requests.RequestException as e:
            ultimo = str(e)
        log(f"  tentativa {i + 1} falhou: {ultimo}")
        if "apikey" in ultimo.lower():
            break  # chave errada: não adianta repetir
        time.sleep(30 * (i + 1))
    raise RuntimeError(ultimo)


def enviar_para_todos(texto: str) -> int:
    """Envia para cada destinatário; uma falha não impede os demais. Retorna quantos receberam."""
    lista = destinatarios()
    if not lista:
        raise RuntimeError("Nenhum destinatário configurado (secret CALLMEBOT_DESTINATARIOS).")
    ok = 0
    for n, (nome, fone, chave) in enumerate(lista):
        if n:
            time.sleep(8)  # pausa entre envios para não sobrecarregar o CallMeBot
        try:
            enviar_whatsapp(texto, fone, chave)
            ok += 1
            log(f"✔ Enviado para {nome}")
        except Exception as e:
            log(f"✘ Falhou para {nome}: {e}")
    log(f"Enviado para {ok} de {len(lista)} destinatário(s).")
    return ok


def salvar_edicao(hoje: dt.date, tema: dict, ed: dict, msg: str) -> None:
    PASTA_EDICOES.mkdir(exist_ok=True)
    art = ed["artigo"]
    md = (
        f"# {hoje.isoformat()} — {tema['nome']}\n\n"
        f"**{ed['titulo_pt']}**  \n*{art['titulo']}*  \n"
        f"{art['primeiro_autor']} · {art['revista']} · {art['ano']} · PMID {art['pmid']}\n\n"
        f"**Desenho:** {ed['desenho']}\n\n{ed['resumo']}\n\n**Na prática:** {ed['pratica']}\n\n"
        f"Link: {link_artigo(art)}\n\n---\n\nMensagem enviada:\n\n```\n{msg}\n```\n"
    )
    (PASTA_EDICOES / f"{hoje.isoformat()}.md").write_text(md, encoding="utf-8")


def esperar_ate(cfg: dict) -> None:
    fuso = ZoneInfo(cfg["fuso"])
    h, m = map(int, str(cfg["horario_envio"]).split(":"))
    agora = dt.datetime.now(fuso)
    alvo = agora.replace(hour=h, minute=m, second=0, microsecond=0)
    espera = (alvo - agora).total_seconds()
    if 0 < espera <= 3 * 3600:
        log(f"Edição pronta. Aguardando {int(espera // 60)} min até {cfg['horario_envio']}...")
        time.sleep(espera)


# ------------------------------------------------------------------ main

def main() -> int:
    ap = argparse.ArgumentParser(description="Jornal Cirúrgico Diário")
    ap.add_argument("--teste", action="store_true", help="não envia nem grava; só mostra a mensagem")
    ap.add_argument("--agora", action="store_true", help="envia sem esperar o horário")
    ap.add_argument("--data", help="simula uma data (AAAA-MM-DD)")
    args = ap.parse_args()

    cfg = carregar_config()
    fuso = ZoneInfo(cfg["fuso"])
    hoje = dt.date.fromisoformat(args.data) if args.data else dt.datetime.now(fuso).date()
    tema, semana, prox = tema_do_dia(cfg, hoje)
    log(f"{hoje} · semana {semana} · tema: {tema['nome']}")

    hist = carregar_historico()
    if not args.teste and not args.agora and any(h["data"] == hoje.isoformat() for h in hist):
        log("A edição de hoje já foi enviada. Nada a fazer.")
        return 0

    enviados = {h["pmid"] for h in hist}
    candidatos, edicao_brasil = [], False
    rev = cfg["revistas"]
    dia_br = str(cfg.get("dia_edicao_brasil") or "").strip().lower()
    if dia_br and isinstance(rev, dict) and rev.get("brasileiras") and DIAS_CONFIG.get(dia_br) == hoje.weekday():
        log("Hoje é dia de Edição Brasil.")
        candidatos = coletar_candidatos(cfg, tema, enviados, rev["brasileiras"], 365, ampliar=False, minimo=1)
        if not candidatos:  # nada do tema da semana: aceita qualquer tema do rodízio
            todos = {"nome": tema["nome"], "termos": " OR ".join(f"({t['termos']})" for t in cfg["temas"])}
            candidatos = coletar_candidatos(cfg, todos, enviados, rev["brasileiras"], 365, ampliar=False, minimo=1)
        edicao_brasil = bool(candidatos)
        if not candidatos:
            log("Sem artigo brasileiro novo; segue a edição normal.")
    if not candidatos:
        candidatos = coletar_candidatos(cfg, tema, enviados, todas_revistas(cfg), cfg["janela_dias"])
    if not candidatos:
        log("Nenhum candidato encontrado no PubMed.")
        return 1
    log(f"{len(candidatos)} candidatos enviados ao Claude.")

    ed = escolher_e_resumir(cfg, tema, candidatos)
    ed["edicao_brasil"] = edicao_brasil
    msg = montar_mensagem(ed, tema, semana, hoje, prox)
    print("\n" + "=" * 60 + "\n" + msg + "\n" + "=" * 60 + "\n", flush=True)

    if args.teste:
        log("Modo teste: nada foi enviado nem gravado.")
        return 0

    if not args.agora:
        esperar_ate(cfg)
    if enviar_para_todos(msg) == 0:
        raise RuntimeError("A mensagem não foi entregue a ninguém.")

    hist.append({"data": hoje.isoformat(), "pmid": ed["artigo"]["pmid"], "tema": tema["nome"],
                 "titulo": ed["artigo"]["titulo"], "link": link_artigo(ed["artigo"])})
    salvar_historico(hist)
    salvar_edicao(hoje, tema, ed, msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
