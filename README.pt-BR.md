# Poli Baja — Módulo de Telemetria CAN

[English](README.md) · **Português**

> **Telemetria e aquisição de dados via barramento CAN**, de código aberto, para carros de **Baja SAE
> Brasil**, **Fórmula SAE** e **Formula Student**. Uma Raspberry Pi no carro envia os dados por 4G, e
> o box acompanha tudo ao vivo no Grafana (MQTT → InfluxDB → Grafana), com cronometragem de voltas,
> mapa da pista por GPS, vídeo e alertas. É a aplicação de referência do
> [**Framework de Projeto para Sistemas Embarcados em Veículos de Competição**](https://github.com/competition-embedded-framework/embedded-design-framework)
> (Trabalho de Formatura, Escola Politécnica da USP, 2026).

Telemetria CAN para o carro da Equipe Poli Baja. Uma Raspberry Pi no veículo (uma **Zero 2 W** ou uma
3B+) escuta o barramento sem transmitir (*listen-only*), decodifica as mensagens com uma DBC, reduz a
taxa de amostragem e publica por 4G para um PC da equipe. Lá, Mosquitto, Telegraf, InfluxDB e Grafana
transformam os dados em painéis que o box acompanha.

Feito para equipe universitária: barato, reproduzível e pensado para aguentar uma pista no meio do
mato, sem Wi-Fi e com uma conexão que cai.

> A documentação técnica completa ([`docs/MANUAL.md`](docs/MANUAL.md) e [`docs/INIT.md`](docs/INIT.md))
> está em inglês. Este arquivo resume o projeto em português.

---

## Comece por aqui

**[`docs/MANUAL.md`](docs/MANUAL.md) é o único documento de instruções.** Montar, rodar e depurar, na
ordem de colocação em funcionamento, com um critério de aprovação (*gate*) no fim de cada parte.
**[`docs/INIT.md`](docs/INIT.md)** é a lista de configuração das duas máquinas: o que se faz uma vez, o
que se faz a cada sessão e o que não se faz mais. Cada passo aponta para a parte do manual.

| Se você está… | Vá para |
|---|---|
| Chegando agora no projeto | Parte 1 e depois Parte 12: dá para provar a cadeia inteira de software numa noite, sem carro, sem hardware CAN e sem modem |
| Configurando um PC ou um cartão SD do zero | [`docs/INIT.md`](docs/INIT.md) |
| Configurando o servidor | Parte 9, ou [INIT §A](docs/INIT.md#a-server-pc--first-time) |
| Ligando o módulo no carro | Partes 3 a 5 |
| Na pista, com algo quebrado | Parte 18, ou [INIT §F](docs/INIT.md#f-when-initialization-does-not-take) |
| Decidindo se dá para confiar, ou repetindo os ensaios | [`docs/VALIDATION.md`](docs/VALIDATION.md) e a seção [Validação](#validação) abaixo |

### Os comandos que você vai digitar de fato

| Quero… | Comando | Onde |
|---|---|---|
| Subir o servidor | `docker compose -f docker-compose.pc.yml up -d` | PC, `server/pc/`, Git Bash |
| Saber se a Pi subiu | `sudo /opt/baja/boot_check.sh` | Pi — [Parte 11.6](docs/MANUAL.md) |
| **Desligar o início automático** | `sudo /opt/baja/autostart.sh off` | Pi — trabalho de bancada, religação |
| **Religar o início automático** | `sudo /opt/baja/autostart.sh on` | Pi — **antes de o carro sair** |
| Ver o que a Pi fará no próximo boot | `sudo /opt/baja/autostart.sh` | Pi |
| Saber se o GPS funciona | `sudo /opt/baja/gps_check.py` | Pi, **ao ar livre** — [Parte 7.2](docs/MANUAL.md) |
| Mandar a câmera para o Grafana (ou parar) | `sudo /opt/baja/video.sh live` (`record`, `off`) | Pi — ~360 MB/h de 4G, [Parte 14](docs/MANUAL.md) |
| Ver, conferir e exportar os backups das sessões | `python3 /opt/baja/session_export.py list` (`verify`, `export`) | Pi, ou o PC depois de um `rsync` de `/data/sessions` — [Parte 11.7](docs/MANUAL.md) |

`on`/`off` mudam o **próximo boot**; `start`/`stop` mudam **agora**; `--now` faz os dois. O script
mostra os dois estados toda vez, porque confundir os dois é como uma Pi "desligada" começa a publicar
no box, e um carro "ligado" passa a sessão inteira sem gravar nada.

**No carro não há nada para digitar.** Liga-se o carro: o `can0` sobe em modo só escuta, o HAT 4G
recebe o pulso de PWRKEY, o agente inicia e guarda em disco tudo o que ainda não conseguiu enviar.
Parte 11.6.

---

## Como as partes se encaixam

```
ECUs do carro → barramento CAN → MCP2515 (SPI, só escuta) → baja_agent.py
              ↓ decodifica com baja.dbc, reduz a taxa, agrupa, guarda em disco
              ↓
         modem 4G ──► Tailscale (WireGuard) ──► o PC da equipe
                                                    │
                                          Mosquitto :1883
                                              ├──► Telegraf ──► InfluxDB ──► Grafana
                                              └──► dashboard/app.py (Streamlit)
```

**A mensagem MQTT já é line protocol do InfluxDB.** O Telegraf entende o formato sem conversão, então
não há código de "cola" em lugar nenhum. O painel de bancada em Streamlit lê os mesmos bytes sozinho,
em ~120 linhas, sem banco de dados.

Duas consequências que vale saber antes de mudar qualquer coisa:

- **Não há TLS, de propósito.** O Tailscale é WireGuard: o transporte já é cifrado e autenticado, e o
  broker não fica exposto à internet. As senhas do MQTT e a ACL continuam valendo: o Tailscale decide
  *quais máquinas* chegam à porta, e a ACL decide *o que cada conta pode fazer*. Parte 8 do manual.
- **O servidor não fica sempre ligado, e isso é intencional.** O agente guarda os dados no cartão SD e
  reenvia depois com os horários originais. Assim, um dia de teste com o PC desligado fica registrado
  inteiro.

---

## Estrutura

```
docs/MANUAL.md        o manual (em inglês)
docs/INIT.md          lista de configuração das duas máquinas, apontando para o manual
docs/VALIDATION.md    relatório de validação em bancada (em inglês): 23 ensaios, método, resultados e limites
CLAUDE.md             contexto do projeto para uma nova sessão de IA

car/                  roda no veículo: agente, DBC, unidades systemd, ferramentas de simulação
car/firmware/         nós CAN de bancada com STM32 (Blue Pill)
server/pc/            O SERVIDOR: compose, configurações do mosquitto, telegraf e mediamtx, setup.sh
server/dev/           ambientes de bancada: só o broker, e o ensaio com quatro contêineres
server/grafana/       a definição do painel, comum aos dois ambientes
server/influx/        provision.sh, backfill.sh e a tarefa de redução para 1 s
server/mosquitto/acl  permissão de escrita por carro, conta `pit` só de leitura
dashboard/            app Streamlit que lê o MQTT direto: ferramenta de bancada e de box
```

---

## Versão curta

**Servidor, uma vez:**

```bash
cd server/pc
cp .env.example .env && $EDITOR .env      # segredos: openssl rand -base64 24 | tr -d '/+='
./setup.sh
docker compose -f docker-compose.pc.yml up -d
cd .. && ./influx/provision.sh
```

**Bancada, sem carro:**

```bash
# na Pi -- sudo bash install.sh --bench faz o vcan0 sobreviver ao reboot
cd ~/Telemetria/car
python3 tools/can_forge.py --channel vcan0 &   # o barramento: rotação, velocidade, freios, combustível
python3 tools/gps_forge.py &                   # a posição: uma volta sintética, já que em ambiente fechado não há sinal de GPS
python3 baja_agent.py config/agent.local.yaml
```

São dois simuladores porque, neste carro, a posição não passa pelo CAN: ela vem do GNSS do modem, e um
GNSS dentro de casa nunca pega sinal. O `gps_forge.py` alimenta a thread de GPS do agente pela
interface local ([Parte 7.3b](docs/MANUAL.md)). Sem ele tudo continua rodando; só o mapa fica vazio,
e o agente avisa depois de dez segundos.

Se for rodar o agente à mão assim, desligue antes o agente instalado, para os dois não disputarem o
armazenamento: `sudo /opt/baja/autostart.sh off --now`.

O Grafana fica em `http://baja-server:3000`, acessível de qualquer aparelho da tailnet.

No Windows, use o **Git Bash** para tudo. O `cmd` ignora aspas simples e o PowerShell remove as aspas
duplas internas dos argumentos. Isso transforma uma consulta Flux em `undefined identifier telemetry`,
um erro que parece exatamente um banco vazio.

---

## Regras de projeto

1. **O CAN é só escuta.** O módulo nunca pode perturbar um barramento do qual o trem de força depende.
2. **O disco local é a fonte da verdade; a rede é "melhor esforço".** É isso que torna aceitável um
   servidor que não fica sempre ligado.
3. **Toda conexão parte do carro.** O CGNAT da operadora impede que algo se conecte *ao* carro.
4. **Telemetria vem antes do vídeo.** Se a conexão piora, quem perde é a imagem, não os dados.
5. **Grave vídeo em `.ts`, nunca em `.mp4`.** Segmentos TS sobrevivem a um corte de energia.
6. **Sistema de arquivos raiz só leitura.** Corromper o cartão SD num corte de energia é a falha de
   campo número 1.
7. **Prove cada etapa antes de acrescentar a próxima.**

Se uma mudança viola uma dessas regras, diga isso em vez de contorná-la.

---

## Situação

A cadeia de software inteira foi provada de ponta a ponta com quadros CAN simulados, incluindo o
banco de dados e o comportamento de queda de conexão e reenvio. O `server/pc/` está rodando e o
Tailscale está ativo nas duas máquinas.

**Em 11/10/2026 a Pi Zero 2 W subiu na bancada com o HAT CAN real (alimentado por dois nós STM32), a
câmera real e o modem 4G real**, e passou por quatro boots sem supervisão após corte de energia, um deles só com
4G e Wi-Fi desligado, com ~155–165 MB livres dos 512 MB com tudo rodando, inclusive vídeo. A
[Parte 20](docs/MANUAL.md) traz os números e, tão importante quanto, o que isso *não* cobre: **nada foi
validado no carro real ainda**. A Pi de bancada tem um relógio DS3231 (desde 02/12/2026), então o
primeiro minuto de cada boot não sai mais com o horário errado (Parte 7.7.3).

**Em aberto:** a `car/baja.dbc` (v0.3) é o conjunto real de sensores do carro, mas a tabela `rates:`
do `agent.yaml` é só um ponto de partida: cada número ali é uma decisão de banda a rever numa pista
de verdade. A lista completa está na Parte 19 do manual.

## Validação

Entre 1 e 5 de dezembro de 2026 o módulo completo (Pi Zero 2 W, HAT CAN, modem 4G, câmera) e o
servidor do box passaram por **23 ensaios de bancada, todos aprovados**. Duas placas STM32 fizeram o
papel das ECUs do carro, com um contador em cada quadro para medir perda. O relatório completo, com
montagem, instrumentos, método e o que **não** foi coberto, está em
[`docs/VALIDATION.md`](docs/VALIDATION.md) (em inglês). Os destaques:

| Ensaio | Resultado |
|---|---|
| Barramento CAN, só escuta | 150 010 quadros em 600 s: 0 erros, 0 enviados, 0 perdidos |
| Duas sessões de 4 h 30 min (Wi-Fi e 4G ao ar livre) | 0 quadros perdidos em 2,4 milhões; cartão = servidor ponto a ponto, mesmo com 24 quedas reais do 4G |
| Corte de energia sem desligar | até 0,3 s perdido, sessões íntegras |
| Latência pelo 4G | P95 de 0,66 s do carro ao servidor; até 1,4 s até a tela do Grafana |
| Vídeo pelo 4G | 19,6 quadros/s recebidos; atraso de ~2 s (WebRTC e HLS) |
| Consumo em 12 V | 0,403 A (4,83 W) com o vídeo sendo enviado |
| ISO 16750-2 | classe A em 9, 12 e 16 V; tensão reversa de −14 V (3 µA); curto do CAN ao terra; rampa lenta com religação automática |

**O que não foi validado:** nada rodou no carro real. Vibração, câmara climática, estanqueidade e os
transientes da ISO 16750-2 ficaram de fora.

## Repositório relacionado

Este sistema foi desenvolvido aplicando um framework de projeto para eletrônica embarcada em veículos
de competição, com sete fases, rastreabilidade de requisitos, registros de decisão e modelos de
artefatos. O framework e o TCC estão em
**[competition-embedded-framework/embedded-design-framework](https://github.com/competition-embedded-framework/embedded-design-framework)**.
Se você quer montar um sistema parecido na sua equipe, comece por lá para o processo e por aqui para a
implementação.

## Como citar

Use o botão **"Cite this repository"** do GitHub (gerado pelo [`CITATION.cff`](CITATION.cff)), ou:

> GUTIRREZ, Calebe Mignella; TIBANA, Rodrigo Massao. *Desenvolvimento e aplicação de um framework de
> projeto para sistemas eletrônicos embarcados em veículos de competição*. Trabalho de Formatura
> (Engenharia Elétrica) — Escola Politécnica, Universidade de São Paulo, São Paulo, 2026.

## Autores

- **Calebe Mignella Gutirrez** — [CalebeMG](https://github.com/CalebeMG)
- **Rodrigo Massao Tibana** — [massaotibana](https://github.com/massaotibana)

Orientador do TCC: Prof. Dr. Renato Machado Monaro.

Este repositório público parte de uma cópia limpa do repositório privado da equipe (ramo `dbc-v03`,
commit `8b399fa`, 05/12/2026); o histórico completo de desenvolvimento fica lá.

## Licença

MIT — veja [LICENSE](LICENSE).
