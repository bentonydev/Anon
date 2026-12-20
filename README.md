# Thrudheim

Aplicativo local web para clonagem individual ou em sequência de canais, grupos e fóruns do Telegram, com seletor visual de tópicos, roteamento personalizado e escudo anti-ban adaptativo.

## Recursos

- **Login integrado no navegador:** autenticação via sessão salva ou telefone + código + 2FA sem editar código.
- **Seletor visual de canais, supergrupos, fóruns e comunidades:** lista canais, supergrupos, fóruns e comunidades da conta com busca em tempo real, permitindo abrir uma comunidade para visualizar todos os canais/supergrupos internos (incluindo visíveis/ocultos e onde você ainda não entrou).
- **Entrada automática para clonagem:** se você não estiver em um canal ou supergrupo (seja dentro de uma comunidade ou via link `t.me/+...`, `t.me/canal`, `@usuario`), o Thrudheim entra automaticamente para ler e clonar.
- **Criação direta de destino e vínculo opcional à comunidade:** crie um **Grupo com Tópicos (Fórum)**, **Canal** ou **Supergrupo** direto na tela de Destino. Antes de entrar na fila ou iniciar a clonagem (telemetria), um modal opcional pergunta se você deseja conectar o destino a uma **Comunidade** disponível e se prefere deixá-lo **Visível** ou **Oculto**.
- **Roteamento personalizado de tópicos:**
  - Escolher 1, vários ou todos os tópicos da origem.
  - No destino: espelhar automaticamente (com ícones), consolidar em 1 tópico (existente ou novo) ou mapear tópico a tópico.
- **Fila sequencial persistente:** enfileire vários clones, reordene, pause, retome, corrija ícones e recupere erros sem perder checkpoints.
- **Batch Forwarding com escudo anti-ban:** envia mensagens em lotes (10 a 50 por requisição) com ajuste automático de ritmo em caso de `FloodWait` e fallback automático para canais protegidos contra encaminhamento.
- **Criação resiliente de tópicos:** se um `icon_emoji_id` causar `DocumentInvalidError` ou `PremiumAccountRequiredError`, o tópico é criado automaticamente sem ícone sem interromper a fila.

## Estrutura do Projeto

```text
thrudheim/
├── .gitignore
├── .env.example
├── README.md
├── requirements.txt
├── thrudheim.py               # Ponto de entrada (inicia servidor local e abre navegador)
├── assets/
│   └── .gitkeep               # Opcional: coloque sua imagem de fundo (banner.png / banner.jpg) aqui
├── app/
│   ├── __init__.py
│   ├── config.py              # Diretórios, configurações, perfis de velocidade e utilitários
│   ├── schemas.py             # Schemas Pydantic das requisições HTTP
│   ├── telegram_helpers.py    # Compatibilidade Telethon (fóruns, ícones, hashtags e cache)
│   ├── engine.py              # Motor principal (auth, dialogs, tópicos, fila e batch forwarding)
│   └── server.py              # API FastAPI, WebSocket /ws/logs e arquivos estáticos
└── static/
    ├── index.html             # Interface Web (Login Gate + Construtor Visual + Fila + Telemetria)
    ├── css/
    │   └── styles.css         # Tema Obsidian & Cobalt Glass
    └── js/
        └── app.js             # Lógica de interface, roteamento e WebSocket
```

## Instalação

```bash
git clone https://github.com/SEU_USUARIO/thrudheim.git
cd thrudheim
python3 -m venv venv
source venv/bin/activate  # No Windows: venv\Scripts\activate
pip install -r requirements.txt
```

## Como usar

1. Obtenha seu `API_ID` e `API_HASH` em [my.telegram.org](https://my.telegram.org).
2. *(Opcional)* Salve sua imagem de fundo em `assets/banner.png` (ou `.jpg`/`.jpeg`/`.webp`), ou envie diretamente pela interface no botão **Fundo**.
3. Inicie o servidor local:

```bash
python thrudheim.py
```

4. O painel abrirá automaticamente em `http://127.0.0.1:8765`.
5. Faça login na tela inicial (usando uma sessão `.session` existente ou via telefone/código/2FA) e monte suas operações na fila.

## Segurança

Nunca compartilhe nem faça commit dos arquivos `*.session`, `.env` ou `thrudheim_config.json`. Todos eles já estão bloqueados no `.gitignore`.
