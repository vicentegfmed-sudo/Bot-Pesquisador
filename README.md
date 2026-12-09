# 📰 Jornal Cirúrgico Diário

Todo dia às **5h00 (Brasília)** chega no WhatsApp um artigo científico recente, escolhido e resumido em português, sobre o **tema da semana**.

**Como funciona:** GitHub Actions (agendado) → busca no **PubMed** em ~50 revistas de alto impacto (estimativa Qualis A1–A3), incluindo Europa, Ásia e periódicos de hospitais, com prioridade para autores de centros de referência → o **Claude** escolhe o artigo de maior impacto para a prática e escreve o resumo → envio pelo **CallMeBot** → o histórico fica salvo em `historico/` e `edicoes/` (nunca repete artigo).

## Rodízio de temas (1 por semana, segunda a domingo)

1. Fígado · 2. Cirurgia Robótica · 3. Pâncreas · 4. Vias Biliares e Vesícula · 5. Cólon e Reto · 6. Transplante Hepático · 7. Esôfago e Estômago · 8. Parede Abdominal e Hérnias · 9. Cirurgia Bariátrica e Metabólica · 10. Perioperatório, ERAS e Complicações → recomeça.

Aos domingos a mensagem também anuncia o tema da semana seguinte. Às quartas sai a **🇧🇷 Edição Brasil**, com artigo da Revista do Colégio Brasileiro de Cirurgiões ou do ABCD (configurável em `dia_edicao_brasil`).

Para mudar temas, ordem, revistas ou horário: edite `config.yaml`.

## Ativação (uma vez só)

### 1. Chave do CallMeBot
1. Adicione o contato do CallMeBot no celular. O número fica em https://www.callmebot.com/blog/free-api-whatsapp-messages/ (confira lá, porque pode mudar).
2. Envie para ele no WhatsApp: `I allow callmebot to send me messages`
3. Você recebe uma resposta com o seu **APIKEY**.

### 2. Segredos no GitHub
No repositório: **Settings → Secrets and variables → Actions → New repository secret**

| Nome | Valor |
|---|---|
| `ANTHROPIC_API_KEY` | sua chave da API do Claude |
| `CALLMEBOT_PHONE` | seu número com DDI, ex.: `+5564999999999` |
| `CALLMEBOT_APIKEY` | a chave recebida do CallMeBot |
| `CALLMEBOT_DESTINATARIOS` | *(opcional)* outras pessoas, uma por linha: `Nome;+55DDDnúmero;apikey` |

Cada pessoa extra precisa fazer o passo 1 no próprio celular para ter a própria chave.
| `NCBI_API_KEY` | *(opcional)* chave gratuita do PubMed |
| `NCBI_EMAIL` | *(opcional)* seu e-mail, recomendado pelo PubMed |

### 3. Testar
**Actions → Jornal Cirúrgico Diário → Run workflow**
- `teste`: gera a edição e mostra a mensagem no log, sem enviar.
- `enviar`: envia agora para o WhatsApp.

Depois disso, roda sozinho todos os dias.

## Rodar no computador (opcional)

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...  CALLMEBOT_PHONE=...  CALLMEBOT_APIKEY=...
python bot.py --teste                     # mostra a mensagem de hoje
python bot.py --data 2026-12-14 --teste   # simula outro dia
python bot.py --agora                     # envia já
```
