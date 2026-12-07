# Universal Downloader (YouTube, Instagram, TikTok, X & Facebook)

Sistema universal de download de vídeos (**MP4 até 1080p com áudio**) e músicas (**MP3 192 kbps**) construído com **`yt-dlp[default]` + `Deno` + `bgutil PO-Token` + `FFmpeg`**, projetado para rodar **100% gratuito na nuvem (R$ 0/mês)** sem depender do seu PC ligado.

## Arquitetura

- **Frontend (Vercel — Grátis):** Serve a interface web rápida na sua URL e se comunica diretamente com o backend Docker via `BACKEND_URL` (evitando timeouts de 10s e o limite de 4,5 MB da Vercel).
- **Backend (Render Free Docker — Grátis, 512 MB RAM sem cartão):** Roda `yt-dlp[default]`, `Deno`, servidor HTTP `bgutil` PO-Token (`127.0.0.1:4416`) e `FFmpeg` em um container único, com fila assíncrona (`MAX_CONCURRENT_JOBS=1`), barra de progresso real, limpeza automática de arquivos temporários (5 min) e download direto (`Content-Disposition: attachment`).
- **Portável:** Inclui `docker-compose.yml` para rodar localmente ou em qualquer VPS / Koyeb / Oracle Cloud.

---

## Como fazer o Deploy Gratuito (Passo a Passo)

### 1. Subir o Backend no Render Free (via GitHub)

1. Crie uma conta gratuita em [render.com](https://render.com) entrando com seu **GitHub** (não exige cartão no plano Free).
2. Clique em **+ New → Blueprint** e selecione este repositório (`render.yaml` já vem configurado para 512 MB RAM).
3. Nas variáveis solicitadas, preencha:
   - `ALLOWED_ORIGINS` = `https://SEU-APP.vercel.app` *(a URL exata da sua Vercel, sem barra no final)*.
   - As demais variáveis opcionais podem ficar em branco.
4. Clique em **Apply** e aguarde o build do Docker (~3–6 min na primeira vez).
5. Valide acessando a URL gerada pelo Render:
   `https://SEU-SERVICO.onrender.com/api/health`

> Você deve ver `"status": "ok"` com `"ffmpeg": true`, `"deno": true` e `"bgutil_pot": true`.

### 2. Conectar o Frontend na Vercel

1. No painel do seu projeto na **Vercel**, vá em **Settings → Environment Variables**.
2. Adicione:
   - `BACKEND_URL` = `https://SEU-SERVICO.onrender.com` *(sem barra no final)*
3. Faça **Redeploy** do projeto na Vercel.
4. Pronto! Ao abrir sua URL da Vercel, a barra superior mostrará **Motor online • FFmpeg + Deno + PO-Token** *(no plano Free do Render, após 15 min sem uso o container hiberna e acorda automaticamente em ~30–50s)*.

---

## Variáveis de Ambiente Opcionais (Tuning e Anti-Bloqueio)

Se algum dia o IP do container gratuito sofrer bloqueio temporário no YouTube ou Instagram, ou se quiser ajustar o consumo de RAM, você **não precisa alterar o código** — basta configurar nas *Environment Variables* do Render:

| Variável | Descrição |
| :--- | :--- |
| `ALLOWED_ORIGINS` | Lista separada por vírgula de origens autorizadas no CORS (ex.: `https://meu-app.vercel.app`) |
| `ENABLE_BGUTIL` | `1` (padrão) inicia o servidor `bgutil` PO-Token; defina `0` se quiser economizar RAM nos 512 MB |
| `GUNICORN_THREADS` | Número de threads HTTP no Gunicorn (padrão: `4`) |
| `MAX_CONCURRENT_JOBS` | Downloads simultâneos no worker (padrão no Render Free: `1`) |
| `YOUTUBE_COOKIES_B64` | Conteúdo de `cookies.txt` (formato Netscape, de uma **conta secundária**) codificado em Base64 |
| `INSTAGRAM_COOKIES_B64` | Cookies do Instagram em Base64 (útil para Reels que exigem sessão em IPs de nuvem) |
| `PROXY_URL` | Proxy HTTP/SOCKS5 opcional (ex.: `http://user:pass@host:port`) |
| `COBALT_API_URL` | URL opcional de uma instância Cobalt v10 como motor fallback automático |
| `COBALT_API_KEY` | Chave opcional para a instância Cobalt (`Authorization: Api-Key ...`) |
| `AUTO_UPDATE_YTDLP` | Defina `1` para atualizar o `yt-dlp` automaticamente a cada reinício do container |
| `MAX_DURATION_SECONDS` | Duração máxima permitida em segundos (padrão no Render Free: `3600` = 1h) |
| `MAX_FILESIZE_MB` | Tamanho máximo de arquivo em MB (padrão no Render Free: `250`) |
| `JOB_TTL_SECONDS` | Tempo de retenção dos arquivos temporários antes da limpeza (padrão no Render Free: `300` = 5 min) |

---

## Rodando Localmente

### Via Docker (idêntico à produção)
```bash
docker compose up --build
```
Acesse `http://localhost:7860`.

### Testes Automatizados
```bash
pip install -r requirements.txt pytest
pytest -v
```
