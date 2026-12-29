import os
import secrets
import smtplib
from email.message import EmailMessage
from datetime import date, datetime, timedelta
from dotenv import load_dotenv
load_dotenv()
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, send_file
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from flask_bcrypt import Bcrypt
from itsdangerous import URLSafeTimedSerializer, SignatureExpired, BadSignature
import io
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

from models import (
    db, AdminUser, Colaborador, Fornecedor, Dispositivo, ModeloDispositivo, OrdemAssistencia,
    Vale, Acessorio, EntradaAcessorio, SaidaAcessorio, DevolucaoEquipamento
)
from security import login_limiter, DUMMY_BCRYPT_HASH

app = Flask(__name__)
os.makedirs(app.instance_path, exist_ok=True)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'disfonte-ti-chave-segura-2026-xK9mP2qR')
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///consertcell.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['REMEMBER_COOKIE_DURATION'] = timedelta(days=30)
app.config['REMEMBER_COOKIE_SECURE'] = False   # True apenas em HTTPS
app.config['REMEMBER_COOKIE_HTTPONLY'] = True

db.init_app(app)
bcrypt = Bcrypt(app)

# ==================================================
# FLASK-LOGIN: GERENCIADOR DE SESSÕES DE AUTENTICAÇÃO
# ==================================================
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Faça login para acessar o sistema.'
login_manager.login_message_category = 'warning'

@login_manager.user_loader
def load_user(user_id):
    return db.session.get(AdminUser, int(user_id))

# ==========================================
# FILTROS JINJA CUSTOMIZADOS
# ==========================================
@app.template_filter('moeda')
def formato_moeda(valor):
    try:
        val = float(valor or 0.0)
        return f"R$ {val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (ValueError, TypeError):
        return "R$ 0,00"

@app.template_filter('data_br')
def formato_data(val_data):
    if not val_data:
        return "-"
    if isinstance(val_data, str):
        try:
            val_data = datetime.strptime(val_data, '%Y-%m-%d').date()
        except ValueError:
            return val_data
    return val_data.strftime('%d/%m/%Y')

@app.context_processor
def injetar_globais():
    return {'hoje': date.today().strftime('%Y-%m-%d')}

def parse_float_br(valor):
    """Converte valores monetários em formato brasileiro ('1.250,50' ou '1250,50') ou internacional ('1250.50') para float com segurança."""
    if not valor:
        return 0.0
    if isinstance(valor, (int, float)):
        return float(valor)
    texto = str(valor).replace('R$', '').strip()
    if not texto:
        return 0.0
    if ',' in texto:
        texto = texto.replace('.', '').replace(',', '.')
    try:
        return float(texto)
    except (ValueError, TypeError):
        return 0.0


# ==========================================
# CABEÇALHOS DE SEGURANÇA HTTP (DEFESA EM PROFUNDIDADE)
# ==========================================
@app.after_request
def adicionar_cabecalhos_seguranca(response):
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'SAMEORIGIN'
    response.headers['X-XSS-Protection'] = '1; mode=block'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    return response


# ==========================================
# ROTA 1: DASHBOARD
# ==========================================
# ==========================================
# ROTAS DE AUTENTICAÇÃO WEB (LOGIN / LOGOUT / PERFIL)
# ==========================================
@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))

    client_ip = login_limiter.get_client_ip(request)

    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        senha = request.form.get('senha', '')
        lembrar = request.form.get('lembrar') == 'on'

        # 1. Defesa contra Força Bruta: Verifica se o IP ou e-mail estão temporariamente bloqueados
        is_locked, remaining_seconds = login_limiter.is_locked(client_ip, email)
        if is_locked:
            flash(
                f"Bloqueio de segurança ativo: Muitas tentativas incorretas consecutivas. "
                f"Aguarde {remaining_seconds} segundo(s) antes de tentar novamente.",
                "danger"
            )
            return render_template('login.html', bloqueado=True, tempo_restante=remaining_seconds), 429

        if not email or not senha:
            flash("E-mail e senha são obrigatórios.", "danger")
            return render_template('login.html'), 400

        admin = AdminUser.query.filter_by(email=email, ativo=True).first()

        # 2. Defesa contra Timing Attack: tempo constante para e-mail existente ou inexistente
        senha_valida = False
        if admin:
            senha_valida = bcrypt.check_password_hash(admin.senha_hash, senha)
        else:
            bcrypt.check_password_hash(DUMMY_BCRYPT_HASH, senha)

        if admin and senha_valida:
            # Login bem-sucedido: limpa contadores de falhas
            login_limiter.record_success(client_ip, email)
            admin.ultimo_login = datetime.utcnow()
            db.session.commit()
            login_user(admin, remember=lembrar)
            proximo = request.args.get('next')
            flash(f'Bem-vindo, {admin.nome}! Login realizado com sucesso.', 'success')
            return redirect(proximo or url_for('index'))
        else:
            # Falha de autenticação: computa tentativa e aplica bloqueio se atingir limite
            is_now_locked, attempts_left, lock_time = login_limiter.record_failure(client_ip, email)
            if is_now_locked:
                flash(
                    f"Acesso bloqueado por segurança: Número máximo de tentativas excedido. "
                    f"Por favor, aguarde {lock_time} segundos para tentar novamente.",
                    "danger"
                )
                return render_template('login.html', bloqueado=True, tempo_restante=lock_time), 429
            else:
                flash(
                    f"E-mail ou senha incorretos. Tentativas restantes antes do bloqueio: {attempts_left}.",
                    "danger"
                )
                return render_template('login.html', tentativas_restantes=attempts_left), 401

    # Método GET: verifica se está bloqueado preventivamente
    is_locked, remaining_seconds = login_limiter.is_locked(client_ip)
    return render_template('login.html', bloqueado=is_locked, tempo_restante=remaining_seconds)


@app.route('/logout')
@login_required
def logout():
    logout_user()
    flash('Sessão encerrada com segurança.', 'info')
    return redirect(url_for('login'))


def _get_reset_serializer():
    return URLSafeTimedSerializer(app.config['SECRET_KEY'])


def _send_reset_email(to_email, reset_url):
    """Envia e-mail de redefinição de senha via SMTP se configurado no ambiente."""
    mail_server = os.environ.get('MAIL_SERVER')
    mail_port = int(os.environ.get('MAIL_PORT', 587))
    mail_user = os.environ.get('MAIL_USERNAME')
    mail_pass = os.environ.get('MAIL_PASSWORD')
    mail_sender = os.environ.get('MAIL_DEFAULT_SENDER', mail_user or 'noreply@disfonte.com.br')

    if not mail_server or not mail_user or not mail_pass:
        return False

    msg = EmailMessage()
    msg['Subject'] = 'Redefinição de Senha - Consert Cell TI Disfonte'
    msg['From'] = mail_sender
    msg['To'] = to_email
    msg.set_content(
        f"Olá,\n\n"
        f"Recebemos uma solicitação para redefinir sua senha no sistema Consert Cell (TI Disfonte).\n"
        f"Acesse o link abaixo para criar uma nova senha (válido por 1 hora):\n\n"
        f"{reset_url}\n\n"
        f"Se você não solicitou essa alteração, ignore este e-mail."
    )

    if mail_port == 465:
        with smtplib.SMTP_SSL(mail_server, mail_port, timeout=10) as server:
            server.login(mail_user, mail_pass)
            server.send_message(msg)
    else:
        with smtplib.SMTP(mail_server, mail_port, timeout=10) as server:
            server.starttls()
            server.login(mail_user, mail_pass)
            server.send_message(msg)
    return True


@app.route('/esqueci-senha', methods=['POST'])
def esqueci_senha():
    email = request.form.get('email', '').strip().lower()
    if not email:
        flash('Informe o e-mail cadastrado para redefinir a senha.', 'danger')
        return redirect(url_for('login'))

    admin = AdminUser.query.filter_by(email=email, ativo=True).first()
    if admin:
        s = _get_reset_serializer()
        token = s.dumps(admin.email, salt='password-reset-salt')
        reset_url = url_for('redefinir_senha', token=token, _external=True)
        try:
            enviado = _send_reset_email(admin.email, reset_url)
            if enviado:
                flash('Enviamos um link de redefinição para o seu e-mail.', 'success')
            else:
                # Fallback para ambiente local sem SMTP configurado
                flash(
                    f'SMTP não configurado no .env. Link de redefinição (uso local): {reset_url}',
                    'info'
                )
        except Exception as e:
            flash(f'Erro ao enviar e-mail de redefinição: {e}', 'danger')
    else:
        # Mensagem neutra para evitar enumeração de e-mails
        flash('Se o e-mail estiver cadastrado, enviaremos as instruções de redefinição.', 'info')

    return redirect(url_for('login'))


@app.route('/redefinir-senha/<token>', methods=['GET', 'POST'])
def redefinir_senha(token):
    if current_user.is_authenticated:
        return redirect(url_for('index'))

    s = _get_reset_serializer()
    try:
        email = s.loads(token, salt='password-reset-salt', max_age=3600)
    except SignatureExpired:
        flash('O link de redefinição expirou. Solicite um novo.', 'danger')
        return redirect(url_for('login'))
    except BadSignature:
        flash('Link de redefinição inválido.', 'danger')
        return redirect(url_for('login'))

    admin = AdminUser.query.filter_by(email=email, ativo=True).first()
    if not admin:
        flash('Usuário não encontrado ou inativo.', 'danger')
        return redirect(url_for('login'))

    if request.method == 'POST':
        nova_senha = request.form.get('nova_senha', '')
        confirmar_senha = request.form.get('confirmar_senha', '')

        if len(nova_senha) < 6:
            flash('A nova senha deve ter pelo menos 6 caracteres.', 'danger')
            return render_template('redefinir_senha.html', token=token)

        if nova_senha != confirmar_senha:
            flash('As senhas não coincidem.', 'danger')
            return render_template('redefinir_senha.html', token=token)

        admin.senha_hash = bcrypt.generate_password_hash(nova_senha).decode('utf-8')
        db.session.commit()
        flash('Senha redefinida com sucesso! Faça login com sua nova senha.', 'success')
        return redirect(url_for('login'))

    return render_template('redefinir_senha.html', token=token)


@app.route('/configuracoes/perfil', methods=['POST'])
@login_required
def atualizar_perfil():
    """Permite ao administrador alterar seu nome e e-mail vinculado."""
    novo_nome = request.form.get('nome', '').strip()
    novo_email = request.form.get('email', '').strip().lower()

    if not novo_email:
        flash('O e-mail não pode ficar em branco.', 'danger')
        return redirect(request.referrer or url_for('index'))

    # Verifica se outro admin já usa o e-mail
    existente = AdminUser.query.filter(AdminUser.email == novo_email, AdminUser.id != current_user.id).first()
    if existente:
        flash('Este e-mail já está sendo utilizado.', 'danger')
        return redirect(request.referrer or url_for('index'))

    if novo_nome:
        current_user.nome = novo_nome
    current_user.email = novo_email
    db.session.commit()
    flash('Dados do perfil atualizados com sucesso!', 'success')
    return redirect(request.referrer or url_for('index'))


@app.route('/configuracoes/senha', methods=['POST'])
@login_required
def alterar_senha():
    """Permite ao admin trocar sua própria senha."""
    senha_atual = request.form.get('senha_atual', '')
    nova_senha = request.form.get('nova_senha', '')
    confirmar = request.form.get('confirmar_senha', '')

    if not bcrypt.check_password_hash(current_user.senha_hash, senha_atual):
        flash('Senha atual incorreta!', 'danger')
        return redirect(request.referrer or url_for('index'))
    if len(nova_senha) < 6:
        flash('A nova senha precisa ter ao menos 6 caracteres.', 'danger')
        return redirect(request.referrer or url_for('index'))
    if nova_senha != confirmar:
        flash('A confirmação de senha não confere.', 'danger')
        return redirect(request.referrer or url_for('index'))

    current_user.senha_hash = bcrypt.generate_password_hash(nova_senha).decode('utf-8')
    db.session.commit()
    flash('Senha alterada com sucesso!', 'success')
    return redirect(request.referrer or url_for('index'))


@app.route('/configuracoes/novo-token', methods=['POST'])
@login_required
def gerar_novo_token_api():
    """Gera um novo token de API a partir da interface web."""
    current_user.token_api = secrets.token_hex(24)
    db.session.commit()
    flash('Novo Token de API gerado com sucesso!', 'success')
    return redirect(request.referrer or url_for('index'))


# ==========================================
# API REST DE AUTENTICAÇÃO (JSON API ADMIN)
# ==========================================
def obter_admin_autenticado_api():
    """Identifica o administrador autenticado via sessão web ou Bearer Token / Header de API."""
    if current_user.is_authenticated:
        return current_user
    auth_header = request.headers.get('Authorization', '')
    if auth_header.startswith('Bearer '):
        token = auth_header.split(' ', 1)[1].strip()
        admin = AdminUser.query.filter_by(token_api=token, ativo=True).first()
        if admin:
            return admin
    api_key = request.headers.get('X-API-Key') or request.args.get('api_token')
    if api_key:
        admin = AdminUser.query.filter_by(token_api=api_key, ativo=True).first()
        if admin:
            return admin
    return None


@app.route('/api/auth/login', methods=['POST'])
def api_auth_login():
    """Endpoint REST JSON para autenticação com proteção de Rate Limiting e defesa contra Brute-Force."""
    client_ip = login_limiter.get_client_ip(request)
    data = request.get_json(silent=True) or request.form
    email = (data.get('email') or '').strip().lower()
    senha = data.get('senha') or ''

    # 1. Verifica bloqueio ativo por Rate Limit
    is_locked, remaining_seconds = login_limiter.is_locked(client_ip, email)
    if is_locked:
        resp = jsonify({
            'success': False,
            'error': 'rate_limit_exceeded',
            'message': f'Bloqueio temporário por tentativas excessivas. Tente novamente em {remaining_seconds} segundos.',
            'retry_after': remaining_seconds
        })
        resp.status_code = 429
        resp.headers['Retry-After'] = str(remaining_seconds)
        return resp

    if not email or not senha:
        return jsonify({'success': False, 'message': 'E-mail e senha são obrigatórios.'}), 400

    admin = AdminUser.query.filter_by(email=email, ativo=True).first()

    # 2. Defesa contra timing attacks (tempo constante de hash)
    senha_valida = False
    if admin:
        senha_valida = bcrypt.check_password_hash(admin.senha_hash, senha)
    else:
        bcrypt.check_password_hash(DUMMY_BCRYPT_HASH, senha)

    if admin and senha_valida:
        login_limiter.record_success(client_ip, email)
        if not admin.token_api:
            admin.token_api = secrets.token_hex(24)
        admin.ultimo_login = datetime.utcnow()
        db.session.commit()
        login_user(admin)
        return jsonify({
            'success': True,
            'message': 'Autenticado com sucesso.',
            'token': admin.token_api,
            'user': admin.to_dict()
        }), 200

    # Falha: registra tentativa e aplica bloqueio se atingir limite
    is_now_locked, attempts_left, lock_time = login_limiter.record_failure(client_ip, email)
    if is_now_locked:
        resp = jsonify({
            'success': False,
            'error': 'rate_limit_exceeded',
            'message': f'Limite de tentativas excedido. Acesso bloqueado por {lock_time} segundos.',
            'retry_after': lock_time
        })
        resp.status_code = 429
        resp.headers['Retry-After'] = str(lock_time)
        return resp

    return jsonify({
        'success': False,
        'message': f'Credenciais inválidas. Restam {attempts_left} tentativa(s) antes do bloqueio temporário.',
        'attempts_remaining': attempts_left,
        'attempts_left': attempts_left
    }), 401


@app.route('/api/auth/me', methods=['GET'])
def api_auth_me():
    """Retorna dados do administrador logado via sessão ou Token Bearer."""
    admin = obter_admin_autenticado_api()
    if not admin:
        return jsonify({'authenticated': False, 'message': 'Não autenticado.'}), 401
    return jsonify({
        'authenticated': True,
        'user': admin.to_dict()
    }), 200


@app.route('/api/auth/logout', methods=['POST'])
def api_auth_logout():
    """Encerra a sessão atual via API."""
    logout_user()
    return jsonify({'success': True, 'message': 'Sessão encerrada com sucesso.'}), 200


@app.route('/api/auth/perfil', methods=['POST'])
def api_auth_perfil():
    """Atualiza nome e e-mail do administrador via API JSON."""
    admin = obter_admin_autenticado_api()
    if not admin:
        return jsonify({'success': False, 'message': 'Não autenticado.'}), 401

    data = request.get_json(silent=True) or request.form
    novo_email = (data.get('email') or '').strip().lower()
    novo_nome = (data.get('nome') or '').strip()

    if not novo_email:
        return jsonify({'success': False, 'message': 'E-mail é obrigatório.'}), 400

    existente = AdminUser.query.filter(AdminUser.email == novo_email, AdminUser.id != admin.id).first()
    if existente:
        return jsonify({'success': False, 'message': 'E-mail já está em uso.'}), 400

    if novo_nome:
        admin.nome = novo_nome
    admin.email = novo_email
    db.session.commit()
    return jsonify({'success': True, 'message': 'Perfil atualizado.', 'user': admin.to_dict()}), 200


@app.route('/api/auth/alterar-senha', methods=['POST'])
def api_auth_alterar_senha():
    """Altera a senha do administrador via API JSON."""
    admin = obter_admin_autenticado_api()
    if not admin:
        return jsonify({'success': False, 'message': 'Não autenticado.'}), 401

    data = request.get_json(silent=True) or request.form
    senha_atual = data.get('senha_atual') or ''
    nova_senha = data.get('nova_senha') or ''

    if not bcrypt.check_password_hash(admin.senha_hash, senha_atual):
        return jsonify({'success': False, 'message': 'Senha atual incorreta.'}), 400
    if len(nova_senha) < 6:
        return jsonify({'success': False, 'message': 'A nova senha deve ter ao menos 6 caracteres.'}), 400

    admin.senha_hash = bcrypt.generate_password_hash(nova_senha).decode('utf-8')
    db.session.commit()
    return jsonify({'success': True, 'message': 'Senha alterada com sucesso.'}), 200


@app.route('/api/auth/novo-token', methods=['POST'])
def api_auth_novo_token():
    """Regenera o token de API do administrador."""
    admin = obter_admin_autenticado_api()
    if not admin:
        return jsonify({'success': False, 'message': 'Não autenticado.'}), 401

    admin.token_api = secrets.token_hex(24)
    db.session.commit()
    return jsonify({'success': True, 'message': 'Novo token gerado.', 'token': admin.token_api}), 200


# ==========================================
# ROTA 0: ZERAR BANCO (LIMPAR DADOS DE EXEMPLO)
# ==========================================
@app.route('/zerar-banco', methods=['POST'])
@login_required
def zerar_banco():
    """Remove todos os dados operacionais, mantendo apenas o usuário admin."""
    confirmacao = request.form.get('confirmacao', '').strip()
    if confirmacao != 'CONFIRMAR EXCLUSÃO':
        flash('Texto de confirmação incorreto. Nenhum dado foi removido.', 'danger')
        return redirect(url_for('index'))

    try:
        SaidaAcessorio.query.delete()
        EntradaAcessorio.query.delete()
        Vale.query.delete()
        OrdemAssistencia.query.delete()
        Dispositivo.query.delete()
        Acessorio.query.delete()
        Colaborador.query.delete()
        Fornecedor.query.delete()
        db.session.commit()
        flash('Banco de dados zerado com sucesso! O sistema está limpo e pronto para uso real.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Erro ao zerar banco: {str(e)}', 'danger')
    return redirect(url_for('index'))


# ==========================================
# ROTA 1: DASHBOARD
# ==========================================
@app.route('/')
@login_required
def index():
    # Métricas principais
    aparelhos_na_assistencia = OrdemAssistencia.query.filter(
        OrdemAssistencia.status.notin_(['devolvido', 'sem_conserto'])
    ).all()
    
    total_na_assistencia = len(aparelhos_na_assistencia)

    # Ordens atrasadas (> 7 dias e > 15 dias)
    os_atrasadas_criticas = [os for os in aparelhos_na_assistencia if os.dias_fora >= 15]
    os_atrasadas_alerta = [os for os in aparelhos_na_assistencia if 7 <= os.dias_fora < 15]

    # Vales pendentes ou emitidos
    vales_abertos = Vale.query.filter(Vale.status.in_(['pendente', 'emitido'])).all()
    total_vales_valor = sum(v.valor for v in vales_abertos)
    total_vales_qtd = len(vales_abertos)

    # Estoque crítico
    acessorios = Acessorio.query.all()
    itens_baixo_estoque = [a for a in acessorios if a.is_estoque_baixo]
    valor_total_estoque = sum(a.valor_total_estoque for a in acessorios)

    # Gastos do Mês Atual (Empresa) - considera data de retorno (conclusão) ou data de envio se ainda aberta
    data_ref_os = db.func.coalesce(OrdemAssistencia.data_retorno, OrdemAssistencia.data_envio)
    primeiro_dia_mes = date.today().replace(day=1)
    ordens_mes = OrdemAssistencia.query.filter(
        data_ref_os >= primeiro_dia_mes
    ).all()
    
    gasto_mes_empresa = sum(o.valor_empresa for o in ordens_mes if o.valor_empresa)
    gasto_mes_total = sum((o.valor_final or o.valor_orcado or 0) for o in ordens_mes)

    # Aparelhos com custo crítico (> 50% de manutenção)
    dispositivos = Dispositivo.query.filter(Dispositivo.status != 'baixado').all()
    aparelhos_criticos = [d for d in dispositivos if d.is_alerta_bomba]

    # Lista recente de OS em andamento
    os_recentes = OrdemAssistencia.query.order_by(OrdemAssistencia.id.desc()).limit(8).all()

    # Dados para gráfico de gastos dos últimos 6 meses
    dados_meses = []
    labels_meses = []
    hoje = date.today()
    for i in range(5, -1, -1):
        # Mês aproximado
        mes_ref = (hoje.replace(day=1) - timedelta(days=i*30)).replace(day=1)
        nome_mes = mes_ref.strftime('%b/%y').capitalize()
        labels_meses.append(nome_mes)
        
        # Gastos desse mês
        fim_mes = (mes_ref + timedelta(days=32)).replace(day=1)
        os_do_mes = OrdemAssistencia.query.filter(
            data_ref_os >= mes_ref,
            data_ref_os < fim_mes
        ).all()
        gasto = sum(o.valor_empresa for o in os_do_mes if o.valor_empresa)
        dados_meses.append(round(gasto, 2))

    return render_template(
        'index.html',
        total_na_assistencia=total_na_assistencia,
        os_atrasadas_criticas=os_atrasadas_criticas,
        os_atrasadas_alerta=os_atrasadas_alerta,
        total_vales_valor=total_vales_valor,
        total_vales_qtd=total_vales_qtd,
        itens_baixo_estoque=itens_baixo_estoque,
        valor_total_estoque=valor_total_estoque,
        gasto_mes_empresa=gasto_mes_empresa,
        gasto_mes_total=gasto_mes_total,
        aparelhos_criticos=aparelhos_criticos,
        os_recentes=os_recentes,
        chart_labels=labels_meses,
        chart_values=dados_meses
    )


# ==========================================
# ROTA 2: DISPOSITIVOS
# ==========================================
def _validar_linha_telefonica(linha_raw, nao_possui_checked, dispositivo_id=None):
    import re
    if nao_possui_checked:
        return None, True, None
    linha = (linha_raw or '').strip()
    digits = re.sub(r'\D', '', linha)
    if not digits:
        return None, False, "Informe a linha telefônica ou marque 'Não possui linha'."
    if len(digits) < 10 or len(digits) > 11:
        return None, False, "Linha telefônica inválida. Use o formato (XX) XXXXX-XXXX."

    outros = Dispositivo.query.filter(Dispositivo.linha_telefonica.isnot(None))
    if dispositivo_id is not None:
        outros = outros.filter(Dispositivo.id != dispositivo_id)
    for outro in outros.all():
        if re.sub(r'\D', '', outro.linha_telefonica or '') == digits:
            return None, False, f"A linha {linha} já está em uso no dispositivo #{outro.id} ({outro.marca} {outro.modelo} - {outro.identificador})."
    return linha, False, None


@app.route('/dispositivos', methods=['GET', 'POST'])
def dispositivos():
    if request.method == 'POST':
        tipo = request.form.get('tipo', 'celular')
        marca = request.form.get('marca', '').strip()
        modelo = request.form.get('modelo', '').strip()
        imei = request.form.get('imei', '').strip() or None
        serial = request.form.get('serial', '').strip() or None
        patrimonio = request.form.get('patrimonio', '').strip() or None
        data_aquisicao_str = request.form.get('data_aquisicao')
        data_aquisicao = datetime.strptime(data_aquisicao_str, '%Y-%m-%d').date() if data_aquisicao_str else None
        valor_aquisicao = parse_float_br(request.form.get('valor_aquisicao'))
        colaborador_id = request.form.get('colaborador_id') or None
        status = request.form.get('status', 'em_uso')
        observacoes = request.form.get('observacoes', '').strip()

        linha_telefonica, nao_possui_linha, err_linha = _validar_linha_telefonica(
            request.form.get('linha_telefonica'),
            request.form.get('nao_possui_linha') in ('1', 'on', 'true')
        )
        if err_linha:
            flash(err_linha, "danger")
            return redirect(url_for('dispositivos'))

        # Validação do catálogo de modelos ativos
        modelo_cat = ModeloDispositivo.query.filter(
            db.func.lower(db.func.trim(ModeloDispositivo.marca)) == marca.lower(),
            db.func.lower(db.func.trim(ModeloDispositivo.modelo)) == modelo.lower(),
            ModeloDispositivo.ativo == True
        ).first()
        if not modelo_cat:
            flash("Selecione uma marca e modelo válidos e ativos do catálogo!", "danger")
            return redirect(url_for('dispositivos'))

        # Validação básica de IMEI único se informado
        if imei:
            existente = Dispositivo.query.filter_by(imei=imei).first()
            if existente:
                flash(f"Já existe um dispositivo com o IMEI {imei} cadastrado!", "danger")
                return redirect(url_for('dispositivos'))

        novo_disp = Dispositivo(
            tipo=tipo,
            marca=marca,
            modelo=modelo,
            imei=imei,
            serial=serial,
            patrimonio=patrimonio,
            data_aquisicao=data_aquisicao,
            valor_aquisicao=valor_aquisicao,
            colaborador_id=colaborador_id,
            status=status,
            linha_telefonica=linha_telefonica,
            nao_possui_linha=nao_possui_linha,
            observacoes=observacoes
        )
        db.session.add(novo_disp)
        db.session.commit()
        flash(f"Dispositivo {marca} {modelo} cadastrado com sucesso!", "success")
        return redirect(url_for('dispositivos'))

    busca = request.args.get('busca', '').strip()
    filtro_status = request.args.get('status', '').strip()
    filtro_tipo = request.args.get('tipo', '').strip()

    query = Dispositivo.query
    if busca:
        query = query.filter(
            (Dispositivo.marca.ilike(f"%{busca}%")) |
            (Dispositivo.modelo.ilike(f"%{busca}%")) |
            (Dispositivo.imei.ilike(f"%{busca}%")) |
            (Dispositivo.serial.ilike(f"%{busca}%")) |
            (Dispositivo.patrimonio.ilike(f"%{busca}%")) |
            (Dispositivo.linha_telefonica.ilike(f"%{busca}%"))
        )
    if filtro_status:
        query = query.filter_by(status=filtro_status)
    if filtro_tipo:
        query = query.filter_by(tipo=filtro_tipo)

    lista_dispositivos = query.order_by(Dispositivo.id.desc()).all()
    colaboradores = Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all()
    catalogo_modelos = ModeloDispositivo.query.filter_by(ativo=True).order_by(ModeloDispositivo.marca, ModeloDispositivo.modelo).all()
    catalogo_dict = {}
    for cm in catalogo_modelos:
        catalogo_dict.setdefault(cm.marca, []).append(cm.modelo)

    return render_template(
        'dispositivos.html',
        dispositivos=lista_dispositivos,
        colaboradores=colaboradores,
        catalogo_modelos=catalogo_modelos,
        catalogo_dict=catalogo_dict,
        busca=busca,
        filtro_status=filtro_status,
        filtro_tipo=filtro_tipo
    )


def _catalogo_payload():
    ativos = ModeloDispositivo.query.filter_by(ativo=True).order_by(
        ModeloDispositivo.marca, ModeloDispositivo.modelo
    ).all()
    catalogo_dict = {}
    for cm in ativos:
        catalogo_dict.setdefault(cm.marca, []).append(cm.modelo)
    return {
        'catalogo_modelos': [{'id': cm.id, 'marca': cm.marca, 'modelo': cm.modelo} for cm in ativos],
        'catalogo_dict': catalogo_dict,
    }


@app.route('/dispositivos/catalogo/adicionar', methods=['POST'])
@login_required
def adicionar_modelo_catalogo():
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    marca = request.form.get('marca', '').strip()
    modelo = request.form.get('modelo', '').strip()
    if not marca or not modelo:
        msg = "Marca e Modelo são obrigatórios!"
        if is_ajax:
            return jsonify({'ok': False, 'message': msg, 'category': 'danger', **_catalogo_payload()}), 400
        flash(msg, "danger")
        return redirect(url_for('dispositivos'))

    existente = ModeloDispositivo.query.filter(
        db.func.lower(db.func.trim(ModeloDispositivo.marca)) == marca.lower(),
        db.func.lower(db.func.trim(ModeloDispositivo.modelo)) == modelo.lower()
    ).first()

    if existente:
        if existente.ativo:
            msg, cat = f"O modelo {existente.marca} {existente.modelo} já está no catálogo.", "info"
        else:
            existente.ativo = True
            db.session.commit()
            msg, cat = f"Modelo {existente.marca} {existente.modelo} reativado no catálogo!", "success"
    else:
        db.session.add(ModeloDispositivo(marca=marca, modelo=modelo, ativo=True))
        db.session.commit()
        msg, cat = f"Modelo {marca} {modelo} adicionado ao catálogo!", "success"

    if is_ajax:
        return jsonify({'ok': True, 'message': msg, 'category': cat, **_catalogo_payload()})
    flash(msg, cat)
    return redirect(url_for('dispositivos'))


@app.route('/dispositivos/catalogo/<int:id>/remover', methods=['POST'])
@login_required
def remover_modelo_catalogo(id):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    cm = ModeloDispositivo.query.get_or_404(id)
    em_uso = Dispositivo.query.filter(
        db.func.lower(db.func.trim(Dispositivo.marca)) == cm.marca.lower(),
        db.func.lower(db.func.trim(Dispositivo.modelo)) == cm.modelo.lower()
    ).count() > 0

    if em_uso:
        cm.ativo = False
        db.session.commit()
        msg = f"Modelo {cm.marca} {cm.modelo} está em uso e foi apenas desativado do catálogo (dispositivos existentes preservados)."
        cat = "warning"
    else:
        nome = f"{cm.marca} {cm.modelo}"
        db.session.delete(cm)
        db.session.commit()
        msg = f"Modelo {nome} removido do catálogo."
        cat = "success"

    if is_ajax:
        return jsonify({'ok': True, 'message': msg, 'category': cat, **_catalogo_payload()})
    flash(msg, cat)
    return redirect(url_for('dispositivos'))


@app.route('/dispositivos/<int:id>/editar', methods=['POST'])
@login_required
def editar_dispositivo(id):
    disp = Dispositivo.query.get_or_404(id)
    disp.tipo = request.form.get('tipo', disp.tipo)
    disp.marca = request.form.get('marca', disp.marca).strip()
    disp.modelo = request.form.get('modelo', disp.modelo).strip()
    disp.imei = request.form.get('imei', '').strip() or None
    disp.serial = request.form.get('serial', '').strip() or None
    disp.patrimonio = request.form.get('patrimonio', '').strip() or None
    
    data_aquisicao_str = request.form.get('data_aquisicao')
    if data_aquisicao_str:
        disp.data_aquisicao = datetime.strptime(data_aquisicao_str, '%Y-%m-%d').date()
    
    disp.valor_aquisicao = parse_float_br(request.form.get('valor_aquisicao'))
    disp.colaborador_id = request.form.get('colaborador_id') or None
    disp.status = request.form.get('status', disp.status)
    disp.observacoes = request.form.get('observacoes', '').strip()

    linha_telefonica, nao_possui_linha, err_linha = _validar_linha_telefonica(
        request.form.get('linha_telefonica'),
        request.form.get('nao_possui_linha') in ('1', 'on', 'true'),
        dispositivo_id=disp.id
    )
    if err_linha:
        flash(err_linha, "danger")
        return redirect(url_for('dispositivos'))

    disp.linha_telefonica = linha_telefonica
    disp.nao_possui_linha = nao_possui_linha

    db.session.commit()
    flash(f"Dispositivo #{disp.id} atualizado com sucesso!", "success")
    return redirect(url_for('dispositivos'))


@app.route('/dispositivos/<int:id>/historico')
@login_required
def historico_dispositivo(id):
    disp = Dispositivo.query.get_or_404(id)
    ordens = OrdemAssistencia.query.filter_by(dispositivo_id=disp.id).order_by(OrdemAssistencia.data_envio.desc()).all()
    saidas = SaidaAcessorio.query.filter_by(dispositivo_id=disp.id).order_by(SaidaAcessorio.data.desc()).all()
    devolucoes = DevolucaoEquipamento.query.filter_by(dispositivo_id=disp.id).order_by(DevolucaoEquipamento.data.desc(), DevolucaoEquipamento.id.desc()).all()
    return render_template('historico_dispositivo.html', disp=disp, ordens=ordens, saidas=saidas, devolucoes=devolucoes)


@app.route('/dispositivos/<int:id>/excluir', methods=['POST'])
@login_required
def excluir_dispositivo(id):
    """Exclui um dispositivo. Se o usuário confirmar a exclusão forçada, remove também as OS e movimentações vinculadas."""
    disp = Dispositivo.query.get_or_404(id)
    forcar = request.form.get('forcar') == '1'

    total_ordens = len(disp.ordens)
    total_saidas = len(disp.saidas_acessorios)
    total_devolucoes = len(disp.devolucoes)

    if (total_ordens > 0 or total_saidas > 0 or total_devolucoes > 0) and not forcar:
        flash(f"'{disp.marca} {disp.modelo}' possui {total_ordens} OS(s), {total_saidas} saída(s) e {total_devolucoes} devolução(ões) vinculadas. Marque a confirmação para excluir com todo o histórico.", "warning")
        return redirect(url_for('dispositivos'))

    nome = f"{disp.marca} {disp.modelo} ({disp.identificador})"
    try:
        if forcar:
            for o in disp.ordens:
                if o.vale:
                    db.session.delete(o.vale)
                db.session.delete(o)
            for s in disp.saidas_acessorios:
                if s.vale:
                    db.session.delete(s.vale)
                db.session.delete(s)
            for dev in disp.devolucoes:
                vale_dev = dev.vale
                db.session.delete(dev)
                if vale_dev:
                    db.session.delete(vale_dev)
            db.session.flush()

        db.session.delete(disp)
        db.session.commit()
        flash(f"Dispositivo '{nome}' removido com sucesso.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Erro ao remover dispositivo: {str(e)}", "danger")
    return redirect(url_for('dispositivos'))


# ==========================================
# ROTA 3: ORDENS DE ASSISTÊNCIA
# ==========================================
@app.route('/ordens', methods=['GET', 'POST'])
@login_required
def ordens():
    if request.method == 'POST':
        dispositivo_id_raw = request.form.get('dispositivo_id')
        fornecedor_id = request.form.get('fornecedor_id')
        data_envio_str = request.form.get('data_envio')
        data_envio = datetime.strptime(data_envio_str, '%Y-%m-%d').date() if data_envio_str else date.today()
        if data_envio > date.today():
            flash("A data de envio não pode ser superior à data atual!", "danger")
            return redirect(url_for('ordens'))
        defeito = request.form.get('defeito', '').strip()
        valor_orcado = parse_float_br(request.form.get('valor_orcado'))
        observacoes = request.form.get('observacoes', '').strip()

        is_particular = (str(dispositivo_id_raw).strip().lower() == 'particular')

        if is_particular:
            colaborador_id = request.form.get('colaborador_id_particular')
            if not colaborador_id:
                flash("Para ordem de aparelho particular, selecione o colaborador responsável pelo desconto em folha!", "danger")
                return redirect(url_for('ordens'))

            aparelho_particular = request.form.get('aparelho_particular', '').strip() or "Celular Particular"

            nova_os = OrdemAssistencia(
                dispositivo_id=None,
                fornecedor_id=fornecedor_id,
                colaborador_id=int(colaborador_id),
                data_envio=data_envio,
                defeito=defeito,
                valor_orcado=valor_orcado,
                status='enviado',
                observacoes=observacoes,
                is_particular=True,
                aparelho_particular=aparelho_particular
            )
            db.session.add(nova_os)
            db.session.commit()
            flash(f"Ordem de Serviço #{nova_os.id} (Aparelho Particular - {aparelho_particular}) aberta com sucesso!", "success")
            return redirect(url_for('ordens'))

        disp = Dispositivo.query.get_or_404(dispositivo_id_raw)
        colaborador_id = disp.colaborador_id

        if disp.status == 'na_assistencia':
            flash(f"O dispositivo {disp.marca} {disp.modelo} ({disp.identificador}) já está na assistência técnica com uma OS em aberto!", "danger")
            return redirect(url_for('ordens'))

        # Verificar se o aparelho teve OS devolvida nos últimos 90 dias
        data_limite_garantia = date.today() - timedelta(days=90)
        os_recente = OrdemAssistencia.query.filter(
            OrdemAssistencia.dispositivo_id == disp.id,
            OrdemAssistencia.status == 'devolvido',
            OrdemAssistencia.data_retorno >= data_limite_garantia
        ).first()

        nova_os = OrdemAssistencia(
            dispositivo_id=disp.id,
            fornecedor_id=fornecedor_id,
            colaborador_id=colaborador_id,
            data_envio=data_envio,
            defeito=defeito,
            valor_orcado=valor_orcado,
            status='enviado',
            observacoes=observacoes,
            is_particular=False,
            aparelho_particular=None
        )

        # Atualiza status do aparelho
        disp.status = 'na_assistencia'

        db.session.add(nova_os)
        db.session.commit()

        if os_recente:
            flash(
                f"OS #{nova_os.id} aberta com sucesso! ATENÇÃO: Este aparelho retornou de reparo em "
                f"{os_recente.data_retorno.strftime('%d/%m/%Y')} (há menos de 90 dias). Verifique se está na garantia da assistência!",
                "warning"
            )
        else:
            flash(f"Ordem de Serviço #{nova_os.id} aberta com sucesso!", "success")
        return redirect(url_for('ordens'))

    filtro_status = request.args.get('status', '').strip()
    query = OrdemAssistencia.query
    if filtro_status:
        query = query.filter_by(status=filtro_status)

    lista_ordens = query.order_by(OrdemAssistencia.id.desc()).all()
    dispositivos_disponiveis = Dispositivo.query.filter(Dispositivo.status != 'baixado').all()
    fornecedores = Fornecedor.query.filter_by(tipo='assistencia').all()
    if not fornecedores:
        fornecedores = Fornecedor.query.all()
    colaboradores = Colaborador.query.filter_by(ativo=True).all()

    return render_template(
        'ordens.html',
        ordens=lista_ordens,
        dispositivos=dispositivos_disponiveis,
        fornecedores=fornecedores,
        colaboradores=colaboradores,
        filtro_status=filtro_status
    )


@app.route('/ordens/<int:id>/atualizar-status', methods=['POST'])
@login_required
def atualizar_status_ordem(id):
    os_obj = OrdemAssistencia.query.get_or_404(id)
    novo_status = request.form.get('status')
    valor_orcado = request.form.get('valor_orcado')
    if valor_orcado:
        os_obj.valor_orcado = parse_float_br(valor_orcado)
    
    os_obj.status = novo_status
    db.session.commit()
    flash(f"Status da OS #{os_obj.id} atualizado para {novo_status}!", "info")
    return redirect(url_for('ordens'))


@app.route('/ordens/<int:id>/concluir', methods=['POST'])
@login_required
def concluir_ordem(id):
    os_obj = OrdemAssistencia.query.get_or_404(id)
    
    status_final = request.form.get('status_final', 'devolvido') # 'devolvido' ou 'sem_conserto'
    data_retorno_str = request.form.get('data_retorno')
    data_retorno = datetime.strptime(data_retorno_str, '%Y-%m-%d').date() if data_retorno_str else date.today()
    
    if data_retorno < os_obj.data_envio:
        flash("A data de retorno não pode ser anterior à data de envio do aparelho!", "danger")
        return redirect(url_for('ordens'))

    valor_final = parse_float_br(request.form.get('valor_final'))
    causa = request.form.get('causa', 'desgaste_natural')
    laudo = request.form.get('laudo', '').strip()
    responsavel_custo = request.form.get('responsavel_custo', 'empresa')
    
    garantia_dias = int(request.form.get('garantia_dias') or 90)
    garantia_ate = data_retorno + timedelta(days=garantia_dias)

    # Divisão de custos
    if responsavel_custo == 'empresa':
        valor_empresa = valor_final
        valor_colaborador = 0.0
    elif responsavel_custo == 'colaborador':
        valor_empresa = 0.0
        valor_colaborador = valor_final
    else:  # misto
        valor_colaborador = parse_float_br(request.form.get('valor_colaborador'))
        valor_empresa = max(0.0, valor_final - valor_colaborador)

    os_obj.status = status_final
    os_obj.data_retorno = data_retorno
    os_obj.valor_final = valor_final
    os_obj.causa = causa
    os_obj.laudo = laudo
    os_obj.responsavel_custo = responsavel_custo
    os_obj.valor_empresa = valor_empresa
    os_obj.valor_colaborador = valor_colaborador
    os_obj.garantia_ate = garantia_ate

    # Atualiza o dispositivo (se pertencer ao patrimônio da empresa)
    disp = os_obj.dispositivo
    if disp:
        if status_final == 'sem_conserto':
            disp.status = 'baixado'
        else:
            disp.status = 'em_uso' if disp.colaborador_id else 'em_estoque'

    # Se houve valor para o colaborador, gera Vale automaticamente!
    if valor_colaborador > 0 and os_obj.colaborador_id:
        # Verifica se já não existe vale vinculado a esta OS
        vale_existente = Vale.query.filter_by(ordem_id=os_obj.id).first()
        if not vale_existente:
            if os_obj.is_particular:
                motivo_vale = f"Reparo Aparelho Particular OS #{os_obj.id} ({os_obj.aparelho_particular or 'Celular Particular'})"
                obs_vale = f"Aparelho particular consertado via assistência. Desconto em folha autorizado da OS #{os_obj.id}. Laudo: {laudo}"
            else:
                motivo_vale = f"Reparo OS #{os_obj.id} ({causa.replace('_', ' ').title()})"
                obs_vale = f"Gerado automaticamente pelo fechamento da OS #{os_obj.id}. Laudo: {laudo}"

            novo_vale = Vale(
                ordem_id=os_obj.id,
                colaborador_id=os_obj.colaborador_id,
                valor=valor_colaborador,
                data_emissao=data_retorno,
                status='pendente',
                motivo=motivo_vale,
                observacoes=obs_vale
            )
            db.session.add(novo_vale)
            flash(f"OS #{os_obj.id} finalizada! Vale de R$ {valor_colaborador:,.2f} gerado para desconto em folha do colaborador.", "warning")
    else:
        flash(f"OS #{os_obj.id} finalizada com sucesso! Custo da empresa: R$ {valor_empresa:,.2f}.", "success")

    db.session.commit()
    return redirect(url_for('ordens'))


@app.route('/ordens/<int:id>/editar', methods=['POST'])
@login_required
def editar_ordem(id):
    """Permite editar todos os dados de uma Ordem de Serviço (aberta ou concluída)."""
    os_obj = OrdemAssistencia.query.get_or_404(id)

    fornecedor_id = request.form.get('fornecedor_id')
    if fornecedor_id:
        os_obj.fornecedor_id = int(fornecedor_id)
    
    colaborador_id = request.form.get('colaborador_id')
    os_obj.colaborador_id = int(colaborador_id) if colaborador_id else None

    data_envio_str = request.form.get('data_envio')
    if data_envio_str:
        nova_data_envio = datetime.strptime(data_envio_str, '%Y-%m-%d').date()
        if nova_data_envio > date.today():
            flash("A data de envio não pode ser superior à data atual!", "danger")
            return redirect(url_for('ordens'))
        os_obj.data_envio = nova_data_envio

    defeito = request.form.get('defeito')
    if defeito:
        os_obj.defeito = defeito.strip()

    status = request.form.get('status')
    if status:
        os_obj.status = status

    os_obj.valor_orcado = parse_float_br(request.form.get('valor_orcado'))
    os_obj.valor_final = parse_float_br(request.form.get('valor_final'))
    os_obj.causa = request.form.get('causa') or None
    os_obj.laudo = request.form.get('laudo', '').strip() or None
    os_obj.responsavel_custo = request.form.get('responsavel_custo', 'empresa')

    # Divisão de valores
    if os_obj.responsavel_custo == 'empresa':
        os_obj.valor_empresa = os_obj.valor_final
        os_obj.valor_colaborador = 0.0
    elif os_obj.responsavel_custo == 'colaborador':
        os_obj.valor_empresa = 0.0
        os_obj.valor_colaborador = os_obj.valor_final
    else:  # misto
        val_colab = parse_float_br(request.form.get('valor_colaborador'))
        os_obj.valor_colaborador = val_colab
        os_obj.valor_empresa = max(0.0, os_obj.valor_final - val_colab)

    data_retorno_str = request.form.get('data_retorno')
    if data_retorno_str:
        os_obj.data_retorno = datetime.strptime(data_retorno_str, '%Y-%m-%d').date()
    elif os_obj.status in ['devolvido', 'sem_conserto'] and not os_obj.data_retorno:
        os_obj.data_retorno = date.today()

    os_obj.observacoes = request.form.get('observacoes', '').strip() or None

    if os_obj.is_particular:
        aparelho_part = request.form.get('aparelho_particular')
        if aparelho_part:
            os_obj.aparelho_particular = aparelho_part.strip()

    # Atualiza o dispositivo de acordo com o status da OS
    disp = os_obj.dispositivo
    if disp:
        if os_obj.status == 'sem_conserto':
            disp.status = 'baixado'
        elif os_obj.status == 'devolvido':
            disp.status = 'em_uso' if disp.colaborador_id else 'em_estoque'
        else:
            disp.status = 'na_assistencia'

    # Sincroniza o Vale vinculado se necessário
    if os_obj.valor_colaborador > 0 and os_obj.colaborador_id:
        motivo_vale = f"Reparo Aparelho Particular OS #{os_obj.id} ({os_obj.aparelho_particular or 'Celular Particular'})" if os_obj.is_particular else f"Reparo OS #{os_obj.id} ({str(os_obj.causa or 'manutencao').replace('_', ' ').title()})"
        if os_obj.vale:
            os_obj.vale.valor = os_obj.valor_colaborador
            os_obj.vale.colaborador_id = os_obj.colaborador_id
            os_obj.vale.motivo = motivo_vale
        else:
            novo_vale = Vale(
                ordem_id=os_obj.id,
                colaborador_id=os_obj.colaborador_id,
                valor=os_obj.valor_colaborador,
                data_emissao=os_obj.data_retorno or date.today(),
                status='pendente',
                motivo=motivo_vale
            )
            db.session.add(novo_vale)
    elif os_obj.vale:
        db.session.delete(os_obj.vale)

    db.session.commit()
    flash(f"Ordem de Serviço #{os_obj.id} atualizada com sucesso!", "success")
    return redirect(url_for('ordens'))


@app.route('/ordens/<int:id>/desfazer-conclusao', methods=['POST'])
@login_required
def desfazer_conclusao_ordem(id):
    """Reabre uma OS que já havia sido finalizada/devolvida por engano."""
    os_obj = OrdemAssistencia.query.get_or_404(id)

    os_obj.status = 'em_reparo'
    os_obj.data_retorno = None
    os_obj.garantia_ate = None

    # Devolve o dispositivo para 'na_assistencia'
    disp = os_obj.dispositivo
    if disp:
        disp.status = 'na_assistencia'

    # Se havia gerado vale nesta OS, remove o vale
    if os_obj.vale:
        db.session.delete(os_obj.vale)

    db.session.commit()
    flash(f"Conclusão da OS #{os_obj.id} desfeita! A ordem foi reaberta em reparo e o dispositivo retornou para 'Na Assistência'.", "warning")
    return redirect(url_for('ordens'))


@app.route('/ordens/<int:id>/excluir', methods=['POST'])
@login_required
def excluir_ordem(id):
    """Exclui completamente a OS, removendo vales associados e devolvendo o dispositivo ao status apropriado."""
    os_obj = OrdemAssistencia.query.get_or_404(id)
    disp = os_obj.dispositivo

    if os_obj.vale:
        db.session.delete(os_obj.vale)

    # Devolve o dispositivo ao status apropriado se não houver outras OS abertas
    if disp:
        outras_abertas = OrdemAssistencia.query.filter(
            OrdemAssistencia.dispositivo_id == disp.id,
            OrdemAssistencia.id != os_obj.id,
            OrdemAssistencia.status.notin_(['devolvido', 'sem_conserto'])
        ).first()
        if not outras_abertas:
            disp.status = 'em_uso' if disp.colaborador_id else 'em_estoque'

    db.session.delete(os_obj)
    db.session.commit()
    flash(f"Ordem de Serviço #{id} removida com sucesso. Dispositivo liberado.", "success")
    return redirect(url_for('ordens'))


# ==========================================
# ROTA 4: VALES (RH / DP)
# ==========================================
@app.route('/vales')
@login_required
def vales():
    filtro_status = request.args.get('status', '').strip()
    query = Vale.query
    if filtro_status:
        query = query.filter_by(status=filtro_status)
    
    lista_vales = query.order_by(Vale.id.desc()).all()
    total_pendente = sum(v.valor for v in lista_vales if v.status == 'pendente')
    total_emitido = sum(v.valor for v in lista_vales if v.status == 'emitido')
    total_descontado = sum(v.valor for v in lista_vales if v.status == 'descontado')

    colaboradores = Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all()
    dispositivos = Dispositivo.query.filter(Dispositivo.status != 'baixado').order_by(Dispositivo.marca, Dispositivo.modelo).all()

    return render_template(
        'vales.html',
        vales=lista_vales,
        filtro_status=filtro_status,
        total_pendente=total_pendente,
        total_emitido=total_emitido,
        total_descontado=total_descontado,
        colaboradores=colaboradores,
        dispositivos=dispositivos
    )


@app.route('/vales/novo', methods=['POST'])
@login_required
def criar_vale_manual():
    """Criação manual de vale avulso (ex: perda/extravio de aparelho sem passar por OS)."""
    colaborador_id = request.form.get('colaborador_id')
    dispositivo_id = request.form.get('dispositivo_id')
    valor_raw = request.form.get('valor')
    motivo = request.form.get('motivo', '').strip()
    observacoes = request.form.get('observacoes', '').strip()
    data_emissao_str = request.form.get('data_emissao')
    dar_baixa = request.form.get('dar_baixa') in ['1', 'sim', 'true', 'on']

    if not colaborador_id:
        flash("Selecione um colaborador para emitir o vale!", "danger")
        return redirect(url_for('vales'))

    valor = parse_float_br(valor_raw)
    if valor <= 0:
        flash("O valor a descontar deve ser maior que zero!", "danger")
        return redirect(url_for('vales'))

    if not motivo:
        flash("Informe o motivo do lançamento do vale!", "danger")
        return redirect(url_for('vales'))

    colab = Colaborador.query.get_or_404(colaborador_id)

    data_emissao = date.today()
    if data_emissao_str:
        try:
            data_emissao = datetime.strptime(data_emissao_str, '%Y-%m-%d').date()
        except ValueError:
            data_emissao = date.today()

    disp_obj = None
    if dispositivo_id and dispositivo_id.strip() and dispositivo_id != 'nenhum':
        disp_obj = Dispositivo.query.get(int(dispositivo_id))
        if disp_obj and dar_baixa:
            disp_obj.status = 'baixado'
            nota_baixa = f"Aparelho {disp_obj.marca} {disp_obj.modelo} ({disp_obj.identificador}) baixado no inventário por perda/extravio."
            if observacoes:
                observacoes += f" | {nota_baixa}"
            else:
                observacoes = nota_baixa

    novo_vale = Vale(
        colaborador_id=colab.id,
        dispositivo_id=disp_obj.id if disp_obj else None,
        valor=valor,
        data_emissao=data_emissao,
        status='pendente',
        motivo=motivo,
        observacoes=observacoes or None,
        ordem_id=None,
        saida_acessorio_id=None
    )
    db.session.add(novo_vale)
    db.session.commit()

    flash(f"Vale manual #{novo_vale.id} de {formato_moeda(valor)} criado com sucesso para {colab.nome}!", "success")
    return redirect(url_for('vales'))


@app.route('/vales/<int:id>/imprimir')
@login_required
def imprimir_vale(id):
    """Exibe o termo formal de desconto em folha de pagamento pronto para impressão e assinatura."""
    vale = Vale.query.get_or_404(id)
    return render_template('termo_vale.html', vale=vale)


@app.route('/vales/<int:id>/status', methods=['POST'])
@login_required
def alterar_status_vale(id):
    vale_obj = Vale.query.get_or_404(id)
    novo_status = request.form.get('status')
    vale_obj.status = novo_status
    db.session.commit()
    flash(f"Vale #{vale_obj.id} atualizado para status '{novo_status}'!", "success")
    return redirect(url_for('vales'))


@app.route('/vales/<int:id>/excluir', methods=['POST'])
@login_required
def excluir_vale(id):
    """Exclui um vale do sistema."""
    vale_obj = Vale.query.get_or_404(id)
    id_vale = vale_obj.id
    nome_colab = vale_obj.colaborador.nome if vale_obj.colaborador else 'Colaborador'
    db.session.delete(vale_obj)
    db.session.commit()
    flash(f"Vale #{id_vale} de {nome_colab} excluído com sucesso!", "success")
    return redirect(url_for('vales'))


# ==========================================
# ROTA 5: ACESSÓRIOS & ESTOQUE
# ==========================================
@app.route('/acessorios', methods=['GET', 'POST'])
@login_required
def acessorios():
    if request.method == 'POST':
        nome = request.form.get('nome', '').strip()
        categoria = request.form.get('categoria', 'Geral')
        compatibilidade = request.form.get('compatibilidade', '').strip()
        estoque_minimo = int(request.form.get('estoque_minimo') or 5)
        estoque_inicial = int(request.form.get('estoque_inicial') or 0)
        custo_inicial = parse_float_br(request.form.get('custo_inicial'))

        novo_acess = Acessorio(
            nome=nome,
            categoria=categoria,
            compatibilidade=compatibilidade,
            estoque_atual=estoque_inicial,
            estoque_minimo=estoque_minimo,
            custo_medio=custo_inicial
        )
        db.session.add(novo_acess)
        db.session.commit()
        flash(f"Acessório '{nome}' cadastrado com sucesso!", "success")
        return redirect(url_for('acessorios'))

    itens = Acessorio.query.order_by(Acessorio.nome).all()
    fornecedores = Fornecedor.query.all()
    colaboradores = Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all()
    dispositivos = Dispositivo.query.filter(Dispositivo.status != 'baixado').order_by(
        db.case((Dispositivo.status == 'em_estoque', 0), else_=1),
        Dispositivo.marca,
        Dispositivo.modelo
    ).all()
    ultimas_saidas = SaidaAcessorio.query.order_by(SaidaAcessorio.id.desc()).limit(10).all()

    # Histórico de saídas agrupado, filtrado e paginado (20 por página)
    h_busca = request.args.get('h_busca', '').strip()
    h_inicio = request.args.get('h_inicio', '').strip()
    h_fim = request.args.get('h_fim', '').strip()
    h_tipo = request.args.get('h_tipo', '').strip()
    h_motivo = request.args.get('h_motivo', '').strip()
    h_vale = request.args.get('h_vale', '').strip()
    h_page = max(1, int(request.args.get('h_page') or 1))
    active_tab = request.args.get('tab', 'estoque')
    if any([h_busca, h_inicio, h_fim, h_tipo, h_motivo, h_vale, request.args.get('h_page')]):
        active_tab = 'historico'

    def _fmt_motivo(m):
        if not m:
            return '-'
        if m.strip().lower() in ('reposicao', 'reposição'):
            return 'Reposição'
        return m.strip()

    todas_saidas = SaidaAcessorio.query.order_by(SaidaAcessorio.data.desc(), SaidaAcessorio.id.desc()).all()
    dt_inicio = datetime.strptime(h_inicio, '%Y-%m-%d').date() if h_inicio else None
    dt_fim = datetime.strptime(h_fim, '%Y-%m-%d').date() if h_fim else None

    grupos_map = {}
    grupos_ordem = []
    for s in todas_saidas:
        if dt_inicio and s.data and s.data < dt_inicio:
            continue
        if dt_fim and s.data and s.data > dt_fim:
            continue
        is_equip = (s.tipo_item == 'dispositivo') or (s.acessorio_id is None and s.dispositivo_id is not None)
        if h_tipo == 'equipamento' and not is_equip:
            continue
        if h_tipo == 'acessorio' and is_equip:
            continue
        if h_vale == 'sim' and not s.gerou_vale:
            continue
        if h_vale == 'nao' and s.gerou_vale:
            continue
        motivo_lbl = _fmt_motivo(s.motivo)
        if h_motivo and motivo_lbl.lower() != h_motivo.lower():
            continue

        colab_nome = s.colaborador.nome if s.colaborador else 'Sem colaborador'
        colab_setor = s.colaborador.setor if s.colaborador else '-'
        if is_equip and s.dispositivo:
            item_nome = f"{s.dispositivo.marca} {s.dispositivo.modelo}"
            item_imei = s.dispositivo.imei or s.dispositivo.serial or ''
        else:
            item_nome = s.acessorio.nome if s.acessorio else '-'
            item_imei = ''

        if h_busca:
            termo = h_busca.lower()
            alvo = f"{colab_nome} {item_nome} {item_imei}".lower()
            if termo not in alvo:
                continue

        chave = (s.data, s.colaborador_id or 0)
        if chave not in grupos_map:
            grupos_map[chave] = {
                'id': f"{s.data.strftime('%Y%m%d') if s.data else '0'}_{s.colaborador_id or 0}",
                'data': s.data,
                'colaborador_nome': colab_nome,
                'colaborador_setor': colab_setor,
                'itens': [],
                'motivos': set(),
                'custo_total': 0.0,
                'tem_vale': False,
            }
            grupos_ordem.append(grupos_map[chave])

        g = grupos_map[chave]
        custo_item = float(s.custo_no_momento or 0)
        g['itens'].append({
            'tipo': 'equipamento' if is_equip else 'acessorio',
            'nome': item_nome,
            'imei': item_imei,
            'quantidade': s.quantidade or 1,
            'motivo': motivo_lbl,
            'custo_total': custo_item,
            'gerou_vale': bool(s.gerou_vale),
        })
        g['motivos'].add(motivo_lbl)
        g['custo_total'] += custo_item
        if s.gerou_vale:
            g['tem_vale'] = True

    for g in grupos_ordem:
        nomes_unicos = [it['nome'] for it in g['itens']]
        g['resumo'] = ' + '.join(nomes_unicos[:2]) + (f" (+{len(nomes_unicos) - 2})" if len(nomes_unicos) > 2 else '')
        g['motivo'] = next(iter(g['motivos'])) if len(g['motivos']) == 1 else 'Vários'

    h_totais = {
        'entregas': len(grupos_ordem),
        'itens': sum(len(g['itens']) for g in grupos_ordem),
        'custo': sum(g['custo_total'] for g in grupos_ordem),
    }
    per_page = 20
    h_total_pages = max(1, (len(grupos_ordem) + per_page - 1) // per_page)
    if h_page > h_total_pages:
        h_page = h_total_pages
    grupos_paginados = grupos_ordem[(h_page - 1) * per_page : h_page * per_page]

    h_filtros = {
        'busca': h_busca,
        'inicio': h_inicio,
        'fim': h_fim,
        'tipo': h_tipo,
        'motivo': h_motivo,
        'vale': h_vale,
    }

    return render_template(
        'acessorios.html',
        acessorios=itens,
        grupos_saidas=grupos_paginados,
        h_filtros=h_filtros,
        h_totais=h_totais,
        h_page=h_page,
        h_total_pages=h_total_pages,
        active_tab=active_tab,
        fornecedores=fornecedores,
        colaboradores=colaboradores,
        dispositivos=dispositivos,
        ultimas_saidas=ultimas_saidas
    )


@app.route('/acessorios/entrada', methods=['POST'])
@login_required
def entrada_acessorio():
    acessorio_id = request.form.get('acessorio_id')
    quantidade = int(request.form.get('quantidade') or 0)
    custo_unitario = parse_float_br(request.form.get('custo_unitario'))
    fornecedor_id = request.form.get('fornecedor_id') or None
    nota_fiscal = request.form.get('nota_fiscal', '').strip()
    data_str = request.form.get('data')
    data_entrada = datetime.strptime(data_str, '%Y-%m-%d').date() if data_str else date.today()

    acess = Acessorio.query.get_or_404(acessorio_id)
    
    # Recalcula custo médio ponderado
    custo_total_antigo = acess.estoque_atual * acess.custo_medio
    custo_total_novo = quantidade * custo_unitario
    novo_estoque = acess.estoque_atual + quantidade

    if novo_estoque > 0:
        acess.custo_medio = round((custo_total_antigo + custo_total_novo) / novo_estoque, 2)
    acess.estoque_atual = novo_estoque

    entrada = EntradaAcessorio(
        acessorio_id=acess.id,
        quantidade=quantidade,
        custo_unitario=custo_unitario,
        fornecedor_id=fornecedor_id,
        nota_fiscal=nota_fiscal,
        data=data_entrada
    )
    db.session.add(entrada)
    db.session.commit()
    flash(f"Entrada de {quantidade}x {acess.nome} registrada! Estoque atual: {acess.estoque_atual}.", "success")
    return redirect(url_for('acessorios'))


@app.route('/acessorios/saida', methods=['POST'])
@login_required
def saida_acessorio():
    tipo_saida = request.form.get('tipo_saida', 'acessorio').strip()
    colaborador_id = request.form.get('colaborador_id')
    motivo = request.form.get('motivo', 'novo')  # 'novo', 'reposicao', 'quebra', 'perda'
    gerar_vale = request.form.get('gerar_vale') == 'sim'

    if not colaborador_id:
        flash("Selecione o colaborador que recebeu o item.", "danger")
        return redirect(url_for('acessorios'))

    # Fluxo 1: Saída / Entrega de Celular ou Tablet (Dispositivo)
    if tipo_saida == 'dispositivo':
        dispositivo_saida_id = request.form.get('dispositivo_saida_id') or request.form.get('dispositivo_id')
        if not dispositivo_saida_id:
            flash("Selecione o celular/tablet a ser entregue.", "danger")
            return redirect(url_for('acessorios'))

        disp = Dispositivo.query.get_or_404(dispositivo_saida_id)
        if disp.status == 'baixado':
            flash("Não é possível registrar saída de um aparelho com status 'Baixado'.", "danger")
            return redirect(url_for('acessorios'))

        disp.colaborador_id = int(colaborador_id)
        disp.status = 'em_uso'
        custo_momento = float(disp.valor_aquisicao or 0.0)

        saida = SaidaAcessorio(
            tipo_item='dispositivo',
            acessorio_id=None,
            quantidade=1,
            colaborador_id=int(colaborador_id),
            dispositivo_id=disp.id,
            motivo=motivo,
            custo_no_momento=custo_momento,
            gerou_vale=gerar_vale
        )
        db.session.add(saida)
        db.session.flush()

        if gerar_vale:
            novo_vale = Vale(
                saida_acessorio_id=saida.id,
                dispositivo_id=disp.id,
                colaborador_id=int(colaborador_id),
                valor=custo_momento,
                data_emissao=date.today(),
                status='pendente',
                motivo=f"Equipamento ({motivo.upper()}): {disp.marca} {disp.modelo}",
                observacoes=f"Entrega de equipamento ({disp.identificador}) por {motivo} com geração de vale."
            )
            db.session.add(novo_vale)
            flash(
                f"Saída do aparelho {disp.marca} {disp.modelo} ({disp.identificador}) registrada e Vale de R$ {custo_momento:,.2f} criado!",
                "warning"
            )
        else:
            flash(
                f"Saída do aparelho {disp.marca} {disp.modelo} ({disp.identificador}) registrada e vinculado ao colaborador!",
                "success"
            )

        db.session.commit()
        return redirect(url_for('acessorios'))

    # Fluxo 2: Saída de Acessório de Estoque
    acessorio_id = request.form.get('acessorio_id')
    if not acessorio_id:
        flash("Selecione o acessório a ser entregue.", "danger")
        return redirect(url_for('acessorios'))

    quantidade = int(request.form.get('quantidade') or 1)
    dispositivo_id = request.form.get('dispositivo_id') or None

    acess = Acessorio.query.get_or_404(acessorio_id)
    if acess.estoque_atual < quantidade:
        flash(f"Estoque insuficiente! Saldo atual: {acess.estoque_atual}, solicitado: {quantidade}.", "danger")
        return redirect(url_for('acessorios'))

    acess.estoque_atual -= quantidade
    custo_momento = acess.custo_medio * quantidade

    saida = SaidaAcessorio(
        tipo_item='acessorio',
        acessorio_id=acess.id,
        quantidade=quantidade,
        colaborador_id=colaborador_id,
        dispositivo_id=dispositivo_id,
        motivo=motivo,
        custo_no_momento=custo_momento,
        gerou_vale=gerar_vale
    )
    db.session.add(saida)
    db.session.flush()

    if gerar_vale:
        novo_vale = Vale(
            saida_acessorio_id=saida.id,
            colaborador_id=colaborador_id,
            valor=custo_momento,
            data_emissao=date.today(),
            status='pendente',
            motivo=f"Acessório ({motivo.upper()}): {quantidade}x {acess.nome}",
            observacoes=f"Reposição por {motivo} gerou desconto para o colaborador."
        )
        db.session.add(novo_vale)
        flash(f"Saída de {quantidade}x {acess.nome} registrada e Vale de R$ {custo_momento:,.2f} criado!", "warning")
    else:
        flash(f"Saída de {quantidade}x {acess.nome} registrada com sucesso!", "success")

    db.session.commit()
    return redirect(url_for('acessorios'))


@app.route('/acessorios/devolucao', methods=['POST'])
@login_required
def devolucao_equipamento():
    dispositivo_id = request.form.get('dispositivo_id')
    colaborador_id = request.form.get('colaborador_id') or None
    condicao = request.form.get('condicao', 'ok').strip()
    observacoes = request.form.get('observacoes', '').strip()

    if not dispositivo_id:
        flash("Selecione o equipamento que está sendo devolvido.", "danger")
        return redirect(url_for('acessorios'))

    if condicao not in ('ok', 'sem_carregador', 'quebrado'):
        flash("Condição de devolução inválida.", "danger")
        return redirect(url_for('acessorios'))

    disp = Dispositivo.query.get_or_404(dispositivo_id)
    colab_id_final = int(colaborador_id) if colaborador_id else disp.colaborador_id

    gera_vale = condicao in ('sem_carregador', 'quebrado')
    valor_vale = 0.0

    if gera_vale:
        if not colab_id_final:
            flash("Selecione o colaborador responsável pela devolução para gerar o vale.", "danger")
            return redirect(url_for('acessorios'))

        valor_vale = parse_float_br(request.form.get('valor_vale'))
        if valor_vale <= 0:
            flash("Informe um valor maior que zero para o vale.", "danger")
            return redirect(url_for('acessorios'))

        if condicao == 'sem_carregador':
            motivo_vale = f"Devolução sem carregador: {disp.marca} {disp.modelo}"
            obs_padrao = f"Devolução de equipamento ({disp.identificador}) sem carregador."
        else:
            motivo_vale = f"Devolução com aparelho quebrado: {disp.marca} {disp.modelo}"
            obs_padrao = f"Devolução de equipamento ({disp.identificador}) com avaria/quebra."

        novo_vale = Vale(
            dispositivo_id=disp.id,
            colaborador_id=colab_id_final,
            valor=valor_vale,
            data_emissao=date.today(),
            status='pendente',
            motivo=motivo_vale,
            observacoes=observacoes or obs_padrao
        )
        db.session.add(novo_vale)
        db.session.flush()
    else:
        novo_vale = None

    devolucao = DevolucaoEquipamento(
        dispositivo_id=disp.id,
        colaborador_id=colab_id_final,
        condicao=condicao,
        data=date.today(),
        gerou_vale=gera_vale,
        valor_vale=valor_vale,
        vale_id=novo_vale.id if novo_vale else None,
        observacoes=observacoes or None
    )
    db.session.add(devolucao)

    disp.colaborador_id = None
    disp.status = 'em_estoque'
    db.session.commit()

    if gera_vale:
        flash(
            f"Devolução de {disp.marca} {disp.modelo} ({disp.identificador}) registrada e Vale de R$ {valor_vale:,.2f} criado!",
            "warning"
        )
    else:
        flash(
            f"Devolução de {disp.marca} {disp.modelo} ({disp.identificador}) registrada! Aparelho retornou para 'Em Estoque'.",
            "success"
        )

    return redirect(url_for('acessorios'))


# ==========================================
# ROTA 6: CADASTROS (Colaboradores & Fornecedores)
# ==========================================
@app.route('/cadastros', methods=['GET'])
@login_required
def cadastros():
    return redirect(url_for('colaboradores_page'))


def _filtrar_colaboradores_query():
    q = request.args.get('q', '').strip()
    setor = request.args.get('setor', '').strip()
    funcao = request.args.get('funcao', '').strip()
    cidade = request.args.get('cidade', '').strip()

    query = Colaborador.query
    if q:
        like = f"%{q}%"
        query = query.filter(
            db.or_(
                Colaborador.nome.ilike(like),
                Colaborador.matricula.ilike(like),
                Colaborador.cpf.ilike(like),
                Colaborador.funcao.ilike(like),
                Colaborador.cidade.ilike(like),
                Colaborador.setor.ilike(like),
            )
        )
    if setor:
        query = query.filter(Colaborador.setor == setor)
    if funcao:
        query = query.filter(Colaborador.funcao == funcao)
    if cidade:
        query = query.filter(Colaborador.cidade == cidade)

    return query.order_by(Colaborador.nome), {'q': q, 'setor': setor, 'funcao': funcao, 'cidade': cidade}


@app.route('/cadastros/colaboradores', methods=['GET'])
@login_required
def colaboradores_page():
    query, filtros = _filtrar_colaboradores_query()
    colaboradores = query.all()
    setores = [r[0] for r in db.session.query(Colaborador.setor).distinct().order_by(Colaborador.setor).all() if r[0]]
    funcoes = [r[0] for r in db.session.query(Colaborador.funcao).distinct().order_by(Colaborador.funcao).all() if r[0]]
    cidades = [r[0] for r in db.session.query(Colaborador.cidade).distinct().order_by(Colaborador.cidade).all() if r[0]]
    return render_template(
        'colaboradores.html',
        colaboradores=colaboradores,
        setores=setores,
        funcoes=funcoes,
        cidades=cidades,
        filtros=filtros,
    )


@app.route('/cadastros/colaboradores/exportar', methods=['GET'])
@login_required
def exportar_colaboradores():
    import io
    import openpyxl
    query, _ = _filtrar_colaboradores_query()
    colaboradores = query.all()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Colaboradores"
    ws.append(["Nome Completo", "Setor / Departamento", "Função", "Cidade", "CPF", "Matrícula", "Aparelhos"])
    for c in colaboradores:
        ws.append([
            c.nome,
            c.setor,
            c.funcao or "",
            c.cidade or "",
            c.cpf or "",
            c.matricula or "",
            len(c.dispositivos),
        ])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return send_file(
        output,
        as_attachment=True,
        download_name="colaboradores.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.route('/cadastros/fornecedores', methods=['GET'])
@login_required
def fornecedores_page():
    fornecedores = Fornecedor.query.order_by(Fornecedor.nome).all()
    return render_template('fornecedores.html', fornecedores=fornecedores)


@app.route('/cadastros/colaborador', methods=['POST'])
@login_required
def salvar_colaborador():
    nome = request.form.get('nome', '').strip()
    setor = request.form.get('setor', '').strip()
    matricula = request.form.get('matricula', '').strip() or None
    funcao = request.form.get('funcao', '').strip() or None
    cidade = request.form.get('cidade', '').strip() or None
    cpf = request.form.get('cpf', '').strip() or None

    if not nome or not setor:
        flash("Nome e Setor são obrigatórios!", "danger")
        return redirect(request.referrer or url_for('colaboradores_page'))

    colab = Colaborador(nome=nome, setor=setor, matricula=matricula, funcao=funcao, cidade=cidade, cpf=cpf)
    db.session.add(colab)
    db.session.commit()
    flash(f"Colaborador {nome} adicionado com sucesso!", "success")
    return redirect(request.referrer or url_for('colaboradores_page'))


@app.route('/cadastros/colaborador/<int:id>/editar', methods=['POST'])
@login_required
def editar_colaborador(id):
    colab = Colaborador.query.get_or_404(id)
    nome = request.form.get('nome', '').strip()
    setor = request.form.get('setor', '').strip()
    if not nome or not setor:
        flash("Nome e Setor são obrigatórios!", "danger")
        return redirect(request.referrer or url_for('colaboradores_page'))

    colab.nome = nome
    colab.setor = setor
    colab.matricula = request.form.get('matricula', '').strip() or None
    colab.funcao = request.form.get('funcao', '').strip() or None
    colab.cidade = request.form.get('cidade', '').strip() or None
    colab.cpf = request.form.get('cpf', '').strip() or None
    db.session.commit()
    flash(f"Colaborador {colab.nome} atualizado com sucesso!", "success")
    return redirect(request.referrer or url_for('colaboradores_page'))


@app.route('/cadastros/fornecedor', methods=['POST'])
@login_required
def salvar_fornecedor():
    nome = request.form.get('nome', '').strip()
    tipo = request.form.get('tipo', 'assistencia')
    contato = request.form.get('contato', '').strip()
    cnpj = request.form.get('cnpj', '').strip()
    localizacao = request.form.get('localizacao', '').strip() or None
    observacoes = request.form.get('observacoes', '').strip()

    if not nome:
        flash("Nome do fornecedor é obrigatório!", "danger")
        return redirect(request.referrer or url_for('fornecedores_page'))

    forn = Fornecedor(nome=nome, tipo=tipo, contato=contato, cnpj=cnpj, localizacao=localizacao, observacoes=observacoes)
    db.session.add(forn)
    db.session.commit()
    flash(f"Fornecedor {nome} cadastrado com sucesso!", "success")
    return redirect(request.referrer or url_for('fornecedores_page'))


@app.route('/cadastros/fornecedor/<int:id>/editar', methods=['POST'])
@login_required
def editar_fornecedor(id):
    forn = Fornecedor.query.get_or_404(id)
    nome = request.form.get('nome', '').strip()
    if not nome:
        flash("Nome do fornecedor é obrigatório!", "danger")
        return redirect(request.referrer or url_for('fornecedores_page'))

    forn.nome = nome
    forn.tipo = request.form.get('tipo', 'assistencia')
    forn.contato = request.form.get('contato', '').strip() or None
    forn.cnpj = request.form.get('cnpj', '').strip() or None
    forn.localizacao = request.form.get('localizacao', '').strip() or None
    db.session.commit()
    flash(f"Fornecedor {forn.nome} atualizado com sucesso!", "success")
    return redirect(request.referrer or url_for('fornecedores_page'))


@app.route('/cadastros/colaborador/<int:id>/excluir', methods=['POST'])
@login_required
def excluir_colaborador(id):
    """Exclui colaborador. Desvincula aparelhos para o estoque ou remove registros se forçado."""
    colab = Colaborador.query.get_or_404(id)
    forcar = request.form.get('forcar') == '1'

    total_disp = len(colab.dispositivos)
    total_ordens = len(colab.ordens)
    total_vales = len(colab.vales)

    if (total_disp > 0 or total_ordens > 0 or total_vales > 0) and not forcar:
        flash(f"'{colab.nome}' possui vínculos ({total_disp} aparelho(s), {total_ordens} OS, {total_vales} vale(s)). Confirme com a opção de forçar para desvincular aparelhos e remover o cadastro.", "warning")
        return redirect(url_for('cadastros'))

    nome = colab.nome
    try:
        # Desvincula dispositivos para 'em_estoque'
        for d in colab.dispositivos:
            d.colaborador_id = None
            if d.status == 'em_uso':
                d.status = 'em_estoque'
        for v in colab.vales:
            db.session.delete(v)
        for s in colab.saidas_acessorios:
            db.session.delete(s)
        for o in colab.ordens:
            o.colaborador_id = None

        db.session.delete(colab)
        db.session.commit()
        flash(f"Colaborador '{nome}' removido com sucesso. Os aparelhos foram devolvidos ao estoque.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Erro ao remover colaborador: {str(e)}", "danger")
    return redirect(url_for('cadastros'))


@app.route('/cadastros/fornecedor/<int:id>/excluir', methods=['POST'])
@login_required
def excluir_fornecedor(id):
    """Exclui empresa / fornecedor. Remove histórico com confirmação se forçado."""
    forn = Fornecedor.query.get_or_404(id)
    forcar = request.form.get('forcar') == '1'

    total_ordens = len(forn.ordens)
    total_entradas = len(forn.entradas_acessorios)

    if (total_ordens > 0 or total_entradas > 0) and not forcar:
        flash(f"'{forn.nome}' possui {total_ordens} OS(s) e {total_entradas} entrada(s) de estoque vinculada(s). Confirme a exclusão para remover.", "warning")
        return redirect(url_for('cadastros'))

    nome = forn.nome
    try:
        if forcar:
            for o in forn.ordens:
                if o.vale:
                    db.session.delete(o.vale)
                db.session.delete(o)
            for e in forn.entradas_acessorios:
                db.session.delete(e)
            db.session.flush()

        db.session.delete(forn)
        db.session.commit()
        flash(f"Empresa / Fornecedor '{nome}' removido com sucesso.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Erro ao remover fornecedor: {str(e)}", "danger")
    return redirect(url_for('cadastros'))


@app.route('/acessorios/<int:id>/editar', methods=['POST'])
@login_required
def editar_acessorio(id):
    """Edita dados cadastrais, saldo e custo médio de um item de estoque."""
    acess = Acessorio.query.get_or_404(id)
    nome = request.form.get('nome', '').strip()
    if not nome:
        flash("O nome do item é obrigatório!", "danger")
        return redirect(url_for('acessorios'))

    acess.nome = nome
    acess.categoria = request.form.get('categoria', acess.categoria)
    acess.compatibilidade = request.form.get('compatibilidade', '').strip()
    acess.estoque_minimo = max(0, int(request.form.get('estoque_minimo') or 0))
    acess.estoque_atual = max(0, int(request.form.get('estoque_atual') or 0))
    acess.custo_medio = max(0.0, parse_float_br(request.form.get('custo_medio')))

    db.session.commit()
    flash(f"Item '{acess.nome}' atualizado com sucesso!", "success")
    return redirect(url_for('acessorios'))


@app.route('/acessorios/<int:id>/excluir', methods=['POST'])
@login_required
def excluir_acessorio(id):
    """Exclui item de acessório / equipamento do estoque."""
    acess = Acessorio.query.get_or_404(id)
    forcar = request.form.get('forcar') == '1'

    total_entradas = len(acess.entradas)
    total_saidas = len(acess.saidas)

    if (total_entradas > 0 or total_saidas > 0) and not forcar:
        flash(f"'{acess.nome}' possui movimentações registradas ({total_entradas} entradas, {total_saidas} saídas). Confirme com a opção de forçar para remover.", "warning")
        return redirect(url_for('acessorios'))

    nome = acess.nome
    try:
        if forcar:
            for e in acess.entradas:
                db.session.delete(e)
            for s in acess.saidas:
                if s.vale:
                    db.session.delete(s.vale)
                db.session.delete(s)
            db.session.flush()

        db.session.delete(acess)
        db.session.commit()
        flash(f"Item / Acessório '{nome}' removido com sucesso.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Erro ao remover acessório: {str(e)}", "danger")
    return redirect(url_for('acessorios'))


# ==========================================
# ROTA 7: EXPORTAÇÃO EXCEL
# ==========================================
@app.route('/relatorios/excel')
@login_required
def exportar_excel():
    wb = openpyxl.Workbook()
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    border_thin = Border(
        left=Side(style='thin', color='DDDDDD'),
        right=Side(style='thin', color='DDDDDD'),
        top=Side(style='thin', color='DDDDDD'),
        bottom=Side(style='thin', color='DDDDDD')
    )

    # 1. Aba Ordens de Serviço
    ws_os = wb.active
    ws_os.title = "Ordens de Assistência"
    colunas_os = ["ID", "Dispositivo", "Fornecedor", "Data Envio", "Defeito", "Status", "Valor Final", "Causa", "Responsável", "Custo Empresa", "Vale Colaborador", "Dias Fora"]
    ws_os.append(colunas_os)

    ordens = OrdemAssistencia.query.all()
    for o in ordens:
        if o.is_particular:
            colab_info = f" ({o.colaborador.nome})" if o.colaborador else ""
            disp_txt = f"[Particular] {o.aparelho_particular or 'Aparelho Particular'}{colab_info}"
        elif o.dispositivo:
            disp_txt = f"{o.dispositivo.marca} {o.dispositivo.modelo} ({o.dispositivo.identificador})"
        else:
            disp_txt = "-"
        ws_os.append([
            o.id,
            disp_txt,
            o.fornecedor.nome if o.fornecedor else "-",
            o.data_envio.strftime('%d/%m/%Y') if o.data_envio else "-",
            o.defeito,
            o.status,
            o.valor_final,
            o.causa or "-",
            o.responsavel_custo or "-",
            o.valor_empresa,
            o.valor_colaborador,
            o.dias_fora
        ])

    # 2. Aba Dispositivos
    ws_disp = wb.create_sheet(title="Dispositivos")
    colunas_disp = ["ID", "Tipo", "Marca", "Modelo", "Identificador", "Patrimônio", "Valor Compra", "Total Manutenções", "% Custo", "Colaborador", "Setor", "Status"]
    ws_disp.append(colunas_disp)
    
    dispositivos = Dispositivo.query.all()
    for d in dispositivos:
        ws_disp.append([
            d.id,
            d.tipo,
            d.marca,
            d.modelo,
            d.identificador,
            d.patrimonio or "-",
            d.valor_aquisicao,
            d.custo_total_manutencao,
            f"{d.percentual_custo_aquisicao}%",
            d.colaborador.nome if d.colaborador else "-",
            d.colaborador.setor if d.colaborador else "-",
            d.status
        ])

    # 3. Aba Vales
    ws_vales = wb.create_sheet(title="Vales a Descontar")
    colunas_vales = ["ID Vale", "Colaborador", "Setor", "Valor (R$)", "Data Emissão", "Status", "Origem/Motivo"]
    ws_vales.append(colunas_vales)
    
    vales = Vale.query.all()
    for v in vales:
        ws_vales.append([
            v.id,
            v.colaborador.nome if v.colaborador else "-",
            v.colaborador.setor if v.colaborador else "-",
            v.valor,
            v.data_emissao.strftime('%d/%m/%Y') if v.data_emissao else "-",
            v.status,
            v.motivo or "-"
        ])

    # 4. Aba Estoque
    ws_est = wb.create_sheet(title="Estoque de Acessórios")
    colunas_est = ["Item", "Categoria", "Compatibilidade", "Estoque Atual", "Estoque Mínimo", "Custo Médio", "Valor em Estoque", "Status"]
    ws_est.append(colunas_est)
    
    acessorios = Acessorio.query.all()
    for a in acessorios:
        ws_est.append([
            a.nome,
            a.categoria,
            a.compatibilidade or "-",
            a.estoque_atual,
            a.estoque_minimo,
            a.custo_medio,
            a.valor_total_estoque,
            "CRÍTICO" if a.is_estoque_baixo else "OK"
        ])

    # Estiliza todos os cabeçalhos
    for ws in [ws_os, ws_disp, ws_vales, ws_est]:
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
        for col in ws.columns:
            max_len = max(len(str(cell.value or '')) for cell in col)
            col_letter = openpyxl.utils.get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = max(max_len + 3, 12)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    data_hoje = date.today().strftime('%Y%m%d')
    return send_file(
        output,
        download_name=f"ConsertCell_Relatorio_{data_hoje}.xlsx",
        as_attachment=True,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


def verificar_migracoes():
    """Garante que as colunas e restrições para suporte a Aparelho Particular existam no banco de dados SQLite."""
    try:
        with db.engine.connect() as conn:
            # 1. Verifica se a tabela ordens_assistencia existe
            res = conn.execute(db.text("SELECT name FROM sqlite_master WHERE type='table' AND name='ordens_assistencia'")).fetchone()
            if not res:
                return

            cols = conn.execute(db.text("PRAGMA table_info(ordens_assistencia)")).fetchall()
            col_names = [c[1] for c in cols]
            disp_col = next((c for c in cols if c[1] == 'dispositivo_id'), None)

            # Se dispositivo_id tiver restrição NOT NULL (c[3] == 1), recria a tabela para permitir NULL em aparelho particular
            if disp_col and disp_col[3] == 1:
                conn.execute(db.text("PRAGMA foreign_keys=OFF;"))
                conn.execute(db.text("""
                    CREATE TABLE IF NOT EXISTS ordens_assistencia_migration (
                        id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
                        dispositivo_id INTEGER,
                        fornecedor_id INTEGER NOT NULL,
                        colaborador_id INTEGER,
                        data_envio DATE NOT NULL,
                        defeito TEXT NOT NULL,
                        status VARCHAR(30),
                        valor_orcado FLOAT,
                        valor_final FLOAT,
                        causa VARCHAR(30),
                        laudo TEXT,
                        responsavel_custo VARCHAR(20),
                        valor_empresa FLOAT,
                        valor_colaborador FLOAT,
                        data_retorno DATE,
                        garantia_ate DATE,
                        observacoes TEXT,
                        is_particular BOOLEAN DEFAULT 0,
                        aparelho_particular VARCHAR(150),
                        FOREIGN KEY(dispositivo_id) REFERENCES dispositivos(id),
                        FOREIGN KEY(fornecedor_id) REFERENCES fornecedores(id),
                        FOREIGN KEY(colaborador_id) REFERENCES colaboradores(id)
                    );
                """))
                tem_part = 'is_particular' in col_names
                col_sel = "id, dispositivo_id, fornecedor_id, colaborador_id, data_envio, defeito, status, valor_orcado, valor_final, causa, laudo, responsavel_custo, valor_empresa, valor_colaborador, data_retorno, garantia_ate, observacoes"
                if tem_part:
                    col_sel += ", is_particular, aparelho_particular"
                    conn.execute(db.text(f"INSERT INTO ordens_assistencia_migration SELECT {col_sel} FROM ordens_assistencia;"))
                else:
                    conn.execute(db.text(f"INSERT INTO ordens_assistencia_migration ({col_sel}) SELECT {col_sel} FROM ordens_assistencia;"))

                conn.execute(db.text("DROP TABLE ordens_assistencia;"))
                conn.execute(db.text("ALTER TABLE ordens_assistencia_migration RENAME TO ordens_assistencia;"))
                conn.execute(db.text("PRAGMA foreign_keys=ON;"))
                conn.commit()
            else:
                if 'is_particular' not in col_names:
                    conn.execute(db.text("ALTER TABLE ordens_assistencia ADD COLUMN is_particular BOOLEAN DEFAULT 0;"))
                    conn.commit()
                if 'aparelho_particular' not in col_names:
                    conn.execute(db.text("ALTER TABLE ordens_assistencia ADD COLUMN aparelho_particular VARCHAR(150);"))
                    conn.commit()

            # 2. Verifica se a tabela vales possui a coluna dispositivo_id
            res_vales = conn.execute(db.text("SELECT name FROM sqlite_master WHERE type='table' AND name='vales'")).fetchone()
            if res_vales:
                cols_vales = conn.execute(db.text("PRAGMA table_info(vales)")).fetchall()
                col_names_vales = [c[1] for c in cols_vales]
                if 'dispositivo_id' not in col_names_vales:
                    conn.execute(db.text("ALTER TABLE vales ADD COLUMN dispositivo_id INTEGER REFERENCES dispositivos(id);"))
                    conn.commit()

            # 3. Verifica se saidas_acessorio permite acessorio_id NULL e possui tipo_item (para saída de dispositivos/celulares)
            res_saidas = conn.execute(db.text("SELECT name FROM sqlite_master WHERE type='table' AND name='saidas_acessorio'")).fetchone()
            if res_saidas:
                cols_saidas = conn.execute(db.text("PRAGMA table_info(saidas_acessorio)")).fetchall()
                col_names_saidas = [c[1] for c in cols_saidas]
                acess_col = next((c for c in cols_saidas if c[1] == 'acessorio_id'), None)

                if (acess_col and acess_col[3] == 1) or ('tipo_item' not in col_names_saidas):
                    conn.execute(db.text("PRAGMA foreign_keys=OFF;"))
                    conn.execute(db.text("""
                        CREATE TABLE IF NOT EXISTS saidas_acessorio_migration (
                            id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
                            tipo_item VARCHAR(20) NOT NULL DEFAULT 'acessorio',
                            acessorio_id INTEGER,
                            quantidade INTEGER NOT NULL DEFAULT 1,
                            colaborador_id INTEGER NOT NULL,
                            dispositivo_id INTEGER,
                            motivo VARCHAR(30) DEFAULT 'novo',
                            data DATE NOT NULL,
                            custo_no_momento FLOAT DEFAULT 0.0,
                            gerou_vale BOOLEAN DEFAULT 0,
                            FOREIGN KEY(acessorio_id) REFERENCES acessorios(id),
                            FOREIGN KEY(colaborador_id) REFERENCES colaboradores(id),
                            FOREIGN KEY(dispositivo_id) REFERENCES dispositivos(id)
                        );
                    """))
                    tem_tipo = 'tipo_item' in col_names_saidas
                    if tem_tipo:
                        conn.execute(db.text("""
                            INSERT INTO saidas_acessorio_migration (
                                id, tipo_item, acessorio_id, quantidade, colaborador_id,
                                dispositivo_id, motivo, data, custo_no_momento, gerou_vale
                            )
                            SELECT id, COALESCE(tipo_item, 'acessorio'), acessorio_id, quantidade, colaborador_id,
                                   dispositivo_id, motivo, data, custo_no_momento, gerou_vale
                            FROM saidas_acessorio;
                        """))
                    else:
                        conn.execute(db.text("""
                            INSERT INTO saidas_acessorio_migration (
                                id, tipo_item, acessorio_id, quantidade, colaborador_id,
                                dispositivo_id, motivo, data, custo_no_momento, gerou_vale
                            )
                            SELECT id, 'acessorio', acessorio_id, quantidade, colaborador_id,
                                   dispositivo_id, motivo, data, custo_no_momento, gerou_vale
                            FROM saidas_acessorio;
                        """))
                    conn.execute(db.text("DROP TABLE saidas_acessorio;"))
                    conn.execute(db.text("ALTER TABLE saidas_acessorio_migration RENAME TO saidas_acessorio;"))
                    conn.execute(db.text("PRAGMA foreign_keys=ON;"))
                    conn.commit()
    except Exception as e:
        print(f"[MIGRACAO] Aviso: {e}")


def garantir_usuario_admin():
    """Garante que haja um usuário ADMIN único criado no sistema ao iniciar."""
    admin = AdminUser.query.first()
    if not admin:
        email_padrao = os.environ.get('ADMIN_EMAIL', 'admin@pentest.local').strip().lower()
        senha_padrao = os.environ.get('ADMIN_SENHA', 'admin123')
        nome_padrao = os.environ.get('ADMIN_NOME', 'Administrador Pentest (TI)')
        admin = AdminUser(
            email=email_padrao,
            nome=nome_padrao,
            senha_hash=bcrypt.generate_password_hash(senha_padrao).decode('utf-8'),
            token_api=secrets.token_hex(24),
            ativo=True
        )
        db.session.add(admin)
        db.session.commit()
        print(f"[AUTH] Usuário ADMIN inicial criado: {admin.email} (senha: {senha_padrao})")
    elif not admin.token_api:
        admin.token_api = secrets.token_hex(24)
        db.session.commit()


# Cria as tabelas e garante a existência do usuário admin na inicialização
with app.app_context():
    db.create_all()
    verificar_migracoes()
    garantir_usuario_admin()
    
if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    host = os.environ.get('HOST', '0.0.0.0')
    debug = os.environ.get('FLASK_DEBUG', 'False').lower() in ('true', '1')

    if os.name == 'nt' and os.environ.get('WERKZEUG_RUN_MAIN') != 'true' and os.environ.get('AUTO_OPEN_BROWSER', 'true').lower() == 'true':
        import webbrowser
        import threading
        def abrir_navegador():
            webbrowser.open_new(f'http://127.0.0.1:{port}')
        threading.Timer(1.2, abrir_navegador).start()

    app.run(host=host, port=port, debug=debug)
