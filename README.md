# Consert Cell

Sistema interno simples para controle de celulares e tablets da empresa, ordens de serviço em assistências técnicas, vales de desconto em folha e estoque básico de acessórios.

Projeto feito para resolver a operação do dia a dia — simples, funcional e ainda em evolução (com melhorias e ajustes previstos conforme o uso).

---

## O que ele faz hoje

- **Login administrativo:** acesso protegido por usuário único (sessão web e rotas `/api/auth/*` com token), além de bloqueio temporário por tentativas erradas em memória.
- **Dispositivos:** cadastro de celulares e tablets (IMEI, serial, patrimônio), vínculo com colaboradores e cálculo de quanto já foi gasto em manutenção frente ao valor do aparelho.
- **Ordens de Serviço (OS):** acompanhamento do envio até a devolução (incluindo aparelhos particulares), divisão de custo entre empresa e colaborador, edição e reversão de conclusão.
- **Vales (RH):** geração de vales quando há cobrança do colaborador (OS, acessório ou perda) e impressão do termo.
- **Acessórios:** entrada e saída de itens (películas, capas, cabos, carregadores) com cálculo de custo médio e alerta de estoque mínimo.
- **Cadastros e Relatório:** cadastro de colaboradores e fornecedores, e exportação de planilha `.xlsx` com os dados.

---

## Stack

- **Backend:** Python, Flask, Flask-SQLAlchemy, Flask-Login, Flask-Bcrypt, OpenPyXL
- **Banco:** SQLite (`instance/consertcell.db`)
- **Frontend:** HTML (Jinja2), CSS, Bootstrap 5

---

## Estrutura atual

```text
Consert Cell/
├── app.py              # Rotas web/API, regras de negócio, migrações SQLite e exportação Excel
├── models.py           # Tabelas do banco (SQLAlchemy)
├── security.py         # Limite de tentativas de login (rate limiter em memória)
├── requirements.txt    # Dependências Python
├── instance/           # Banco SQLite local (criado ao rodar)
├── static/             # CSS e imagens
└── templates/          # Páginas HTML (login, painel, dispositivos, ordens, vales, acessórios, cadastros)
```

---

## Como rodar

1. **Crie e ative o ambiente virtual:**
   ```bash
   python -m venv venv
   # Windows:
   venv\Scripts\activate
   # Linux/macOS:
   source venv/bin/activate
   ```

2. **Instale as dependências:**
   ```bash
   pip install -r requirements.txt
   ```

3. **Execute a aplicação:**
   ```bash
   python app.py
   ```

4. Acesse `http://127.0.0.1:5000`.

> Na primeira execução, se não houver administrador cadastrado no banco, um usuário inicial é criado automaticamente (configurável pelas variáveis de ambiente `ADMIN_EMAIL`, `ADMIN_SENHA` e `ADMIN_NOME`, ou usando os valores padrão definidos em `app.py`).
