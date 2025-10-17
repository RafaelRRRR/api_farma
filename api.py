from flask import Flask, request, jsonify
import jwt
import datetime
from functools import wraps
import bcrypt
import json
import os
import os.path
import logging
from dotenv import load_dotenv
import pymysql
import requests
from bs4 import BeautifulSoup
from dbutils.pooled_db import PooledDB
from datetime import date

# Carrega variáveis de ambiente do arquivo .env
load_dotenv()

# Configuração de logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler('api.log')
    ]
)
logger = logging.getLogger(__name__)

# Importações para Google API
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google.oauth2 import service_account
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

app = Flask(__name__)  # Cria a aplicação Flask

# Configurações do Flask
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'sua_chave_super_secreta_aqui')
app.config['DEBUG'] = os.getenv('FLASK_DEBUG', '0') == '1'

# Configurações de IPs permitidos direto das variáveis de ambiente
ADMIN_IP = os.getenv('ADMIN_IP', '127.0.0.1')
ALLOWED_IPS = json.loads(os.getenv('ALLOWED_IPS', '["127.0.0.1"]'))

# Configurações do Google Sheets
GOOGLE_CREDENTIALS_FILE = os.getenv('GOOGLE_CREDENTIALS_FILE', 'credentials.json')
GOOGLE_TOKEN_FILE = os.getenv('GOOGLE_TOKEN_FILE', 'token.json')

GOOGLE_CREDENTIALS_FILE_CAIXA = os.getenv('GOOGLE_CREDENTIALS_FILE_CAIXA', 'credentials_caixa.json')
GOOGLE_TOKEN_FILE_CAIXA = os.getenv('GOOGLE_TOKEN_FILE_CAIXA', 'token_caixa.json')

DB_USER = os.getenv('DB_USER')
DB_PASSWORD = os.getenv('DB_PASSWORD')
DB_HOST = os.getenv('DB_HOST')
DB_NAME = os.getenv('DB_NAME')


pool = PooledDB(
    creator=pymysql,
    maxconnections=10,
    mincached=2,
    host=DB_HOST,
    user=DB_USER,
    password=DB_PASSWORD,
    database=DB_NAME,
    cursorclass=pymysql.cursors.DictCursor
)


def get_db_connection():
    return pool.connection()

def buscar_planilha_id(name):
    connection = get_db_connection()
    cursor = connection.cursor()
    cursor.execute("SELECT planilha_caixa, backup_caixa FROM planilhas WHERE nome = %s", (name,))
    result = cursor.fetchone()
    cursor.close()
    connection.close()
    if result:
        return result['planilha_caixa'], result['backup_caixa']
    else:
        return None, None
    

def buscar_numero_fatura_db(numero_fatura):
    connection = get_db_connection()
    cursor = connection.cursor()
    cursor.execute("SELECT numero_fatura FROM faturas WHERE numero_fatura = %s", (numero_fatura,))
    result = cursor.fetchone()
    cursor.close()
    connection.close()
    
    return result
    

def escrever_fatura_db(dict_fatura, user):
    connection = get_db_connection()
    cursor = connection.cursor()
    numero_fatura = dict_fatura['fatura']
    forma_de_pagamento = dict_fatura['forma_de_pagamento']
    pagamento = dict_fatura['pagamento']
    venda = dict_fatura['venda']
    cliente = dict_fatura['cliente']
    data = datetime.datetime.strptime(dict_fatura['data'], "%d/%m/%Y %H:%M")

    data_da_escrita = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
    valor = dict_fatura['valor'].replace('.', '').replace(',', '.')

    try:
        cursor.execute("INSERT INTO faturas (numero_fatura, forma_de_pagamento, pagamento, venda, valor, cliente, data, data_da_escrita, usuario) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                       (numero_fatura, forma_de_pagamento, pagamento, venda, valor, cliente, data, data_da_escrita, user))
        connection.commit()
        return True
    except pymysql.MySQLError as e:
        app.logger.error(f"Erro ao inserir número da fatura no banco de dados: {e}")
        connection.rollback()
        return False
    finally:
        cursor.close()
        connection.close()
    

def criar_sessao():

    global sessao

    login_url = "https://santamarta.rbr1.com.br/admin/auth/login" 
    identity = "caixa 02" 
    password = "147741147" 
    headers = {'User-Agent': "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/86.0.4240.198 Safari/537.36"}

    with requests.session() as sessao:
        sessao.cookies.set('sma_io', 'n5154fgr586ujl&')
        
        req = sessao.get(login_url, headers=headers).text
        html = BeautifulSoup(req, "html.parser")
        token = html.find("input", {"name": "token"}).attrs["value"]  

        payload = { "token": token, "identity": identity, "password": password}

        res = sessao.post(login_url, data=payload)

 
    return sessao


def buscar_dados(numero_fatura):
    global sessao

    fatura = numero_fatura
    url_fatura = "https://santamarta.rbr1.com.br/admin/pos/view/" + fatura

    if not 'sessao' in globals():
        sessao = criar_sessao()

    r = sessao.get(url_fatura) 
    soup = BeautifulSoup (r.content, "html.parser")

    try:
        receipt_data = soup.find('div', id='receipt-data').get_text()
        start = receipt_data.find('Caixa:')
        end = receipt_data.find('Cliente:')
        caixa_text = receipt_data[start:end].strip()
        caixa = caixa_text[6:].strip()

    except:
        criar_sessao()
        r = sessao.get(url_fatura)
        soup = BeautifulSoup (r.content, "html.parser")
        receipt_data = soup.find('div', id='receipt-data').get_text()
        start = receipt_data.find('Caixa:')
        end = receipt_data.find('Cliente:')
        caixa_text = receipt_data[start:end].strip()
    


    titulo = soup.find("title").get_text()

    linhas_tabela = soup.find_all('tr')

  # Lista para armazenar os resultados
    resultados = []

  # Iterando sobre cada linha para extrair nome e quantidade
    for linha in linhas_tabela:
        # Extraindo os elementos <small>
        small_elements = linha.find_all('small')
        # Verificando se existem pelo menos dois elementos <small>
        if len(small_elements) >= 2:
            # Extraindo a quantidade do produto
            quantidade_produto = small_elements[1].text.split('x')[0].strip().replace(',00', '')
            # Extraindo o nome do produto
            nome_produto = small_elements[0].text.strip().split(':')[1].strip()
            # Formatando o resultado e adicionando à lista
            resultado = f"[{quantidade_produto}] {nome_produto}"
            resultados.append(resultado)

  # Juntando todos os resultados em uma única string
    venda = " / ".join(resultados)


    pegar_cabecario = soup.find('div', {'id' : 'receipt-data'})
    for br in pegar_cabecario.find_all("br"):
        br.replace_with("\n")


    pegar_cliente = pegar_cabecario.get_text().strip()
    cliente = pegar_cliente.split("\n", maxsplit=10)
    procurar_cliente = cliente[7].strip()
    if procurar_cliente[:5].strip() == "Clien":
        cliente = cliente[7]
        cliente = cliente[9:]
    elif procurar_cliente[:5] == "Caixa":
        cliente = cliente[8]
        cliente = cliente[9:]
    else:
        cliente = '-'
    if len(cliente) <= 3:
        cliente = '-'
    else:
        cliente = cliente


    try:
        pegar_forma_de_pagamento = soup.find('table', class_="table table-striped table-condensed")
        forma_de_pagamento = pegar_forma_de_pagamento.find('td').get_text().strip()
        forma_de_pagamento = forma_de_pagamento[17:]
        pagamento = "X"

    except: 
        forma_de_pagamento = "Nota"


    if forma_de_pagamento == "Dinheiro":
        pagamento = 1
        
    elif forma_de_pagamento == "Cartão de Crédito":
        pagamento = 2

    elif forma_de_pagamento == "Pix/PicPay":
        pagamento = 9

    else: 
        pagamento = 3


    pegar_cabecario = soup.find('div', {'id' : 'receipt-data'})
    for br in pegar_cabecario.find_all("br"):
        br.replace_with("\n")

    pegar_data = pegar_cabecario.get_text().strip()
    data = pegar_data.split("\n", maxsplit=10)
    data = data[4].strip()
    data = data[6:].strip()
    if data == '0000-00-00 00:00:00':
        return None


    table = soup.find('table', class_='table-condensed')

    t1 = table.select('tr:last-of-type > th:last-of-type')

    valor = t1[0].get_text().replace(u'R$', u'')

    dicionario_venda = {'fatura':fatura,'forma_de_pagamento': forma_de_pagamento, 'pagamento': pagamento, 'venda': venda, 'cliente': cliente, 'data': data, 'valor': valor}
    
    return dicionario_venda


def montar_escrita(dicionario_venda):

    fatura = dicionario_venda['fatura']
    forma_de_pagamento= dicionario_venda['forma_de_pagamento']
    pagamento= dicionario_venda['pagamento']
    venda= dicionario_venda['venda']
    cliente= dicionario_venda['cliente']
    data= dicionario_venda['data']
    valor= dicionario_venda['valor']

    if pagamento != 3:
        venda_desc = f"{venda} (Fatura {fatura} / {data})"
        venda_completa = [[pagamento, venda_desc, valor],]
    else:
        cliente = "Cliente não identificado" if cliente == '-' else cliente
        venda_desc = f"{cliente} (Fatura {fatura} / {data})"
        venda_completa = [[pagamento, venda_desc, valor],]

    return venda_completa



def gravar_dados_planilha_caixa(planilha_id, aba, venda_completa):

    try:

        SCOPES = ['https://www.googleapis.com/auth/spreadsheets']  # Escopos de acesso à API do Google 

        ler_coluna_a = aba + "!A:A"

    
        creds = None
    
        if os.path.exists(GOOGLE_TOKEN_FILE_CAIXA):
            creds = Credentials.from_authorized_user_file(GOOGLE_TOKEN_FILE_CAIXA, SCOPES)

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(GOOGLE_CREDENTIALS_FILE_CAIXA, SCOPES)
                creds = flow.run_local_server(port=0)
                with open(GOOGLE_TOKEN_FILE_CAIXA, "w") as token:
                    token.write(creds.to_json())

        service = build("sheets", "v4", credentials=creds, cache_discovery=False)
        sheet = service.spreadsheets()  

        sheet = service.spreadsheets()
        result = (
                sheet.values()
                .get(spreadsheetId=planilha_id, range=ler_coluna_a)
                .execute()
            )
        valores = result.get("values", [])

        
        celula = str(len(valores) + 1)
        celula_certa = aba + "!A" + celula


        result = sheet.values().update(
            spreadsheetId=planilha_id,
            range=celula_certa, 
            valueInputOption="USER_ENTERED",
            body={'values': venda_completa}
        ).execute()

        return result

    except HttpError as err:
        app.logger.error(f"Erro HTTP da API do Google: {err}")
        return None
    except Exception as ex:
        app.logger.error(f"Erro ao gravar dados na planilha: {ex}")
        return None



def ip_whitelist(f):
    @wraps(f)
    def ip_check_wrapper(*args, **kwargs):
        # Pega o IP do cliente
        client_ip = request.headers.get('X-Forwarded-For', request.remote_addr).split(',')[0].strip()
        
        # Se for o IP de administração, sempre permite acesso
        if client_ip == ADMIN_IP:
            return f(*args, **kwargs)
        
        # Para IPs comuns, verifica se está na lista de permitidos
        if client_ip not in ALLOWED_IPS:
            app.logger.warning(f"Tentativa de acesso negada para IP: {client_ip}")
            return jsonify({'mensagem': 'Acesso negado para este IP'}), 403
        
        # Se o IP estiver permitido, continua a execução normal
        return f(*args, **kwargs)
    return ip_check_wrapper


def token_required(f):
    @wraps(f)  # Mantém informações da função original
    def token_check_wrapper(*args, **kwargs):
        # Pega o token do cabeçalho Authorization da requisição
        token = request.headers.get('Authorization')
        if token:
            # Remove o prefixo "Bearer " do token, se existir
            token = token.replace("Bearer ", "")
        else:
            # Se não tiver token, retorna erro 401 (não autorizado)
            return jsonify({'mensagem': 'Token não fornecido'}), 401

        try:
            data = jwt.decode(token, app.config['SECRET_KEY'], algorithms=["HS256"])
            current_user = data['user']
        except jwt.ExpiredSignatureError:
            return jsonify({'mensagem': 'Token expirado'}), 401
        except jwt.InvalidTokenError:
            return jsonify({'mensagem': 'Token inválido'}), 401

        return f(current_user, *args, **kwargs)
    return token_check_wrapper


@app.route('/login', methods=['POST'])
@ip_whitelist
def login():
    auth = request.json
    username = auth.get('username')
    password = auth.get('password')

    if not username or not password:
        return jsonify({'mensagem': 'Username e senha são obrigatórios'}), 400

    try:
        # Conecta ao banco de dados
        connection = get_db_connection()
        cursor = connection.cursor()
        
        # Busca o usuário no banco de dados
        cursor.execute("SELECT id, username, password FROM users WHERE username = %s", (username,))
        user = cursor.fetchone()  # Retorna um dicionário ou None
        
        # Fecha a conexão
        cursor.close()
        connection.close()
        
        # Verifica se o usuário existe
        if not user:
            return jsonify({'mensagem': 'Usuário não encontrado'}), 401
        
        # Verifica a senha
        if not bcrypt.checkpw(password.encode('utf-8'), user['password'].encode('utf-8')):
            return jsonify({'mensagem': 'Senha incorreta'}), 401
        
        # Cria o token como antes
        token = jwt.encode({
            'user': username,
            'id': user['id'],
            'exp': datetime.datetime.utcnow() + datetime.timedelta(hours=24)
        }, app.config['SECRET_KEY'], algorithm="HS256")
        
        return jsonify({'token': token})
        
    except Exception as e:
        # Log do erro
        app.logger.error(f"Erro no login: {str(e)}")
        return jsonify({'mensagem': 'Erro ao processar o login'}), 500



@app.route('/api/ips-permitidos', methods=['GET'])
@ip_whitelist
@token_required
def get_allowed_ips(current_user):
    return jsonify({'ips_permitidos': ALLOWED_IPS})


@app.route("/caixa/anotar/<numero_fatura>", methods=["GET"])
@ip_whitelist
@token_required
def anotar_venda(current_user, numero_fatura):
    try:
        user = current_user
        app.logger.info(f"Anotando venda para o usuário: {user}, fatura: {numero_fatura}")
        fatura_db = buscar_numero_fatura_db(numero_fatura)
        if fatura_db:
            return jsonify({'mensagem': 'Fatura já foi registrada anteriormente'}), 400
        dicionario_venda = buscar_dados(numero_fatura)
        if not dicionario_venda:
            return jsonify({'mensagem': 'Fatura não encontrada ou inválida'}), 404
        
        venda_completa = montar_escrita(dicionario_venda)
        planilha_caixa, backup_caixa = buscar_planilha_id(user)
        if not planilha_caixa:
            return jsonify({'mensagem': 'Planilha não encontrada para o usuário'}), 404
        aba = str(date.today().day)
        if not aba.isdigit() or int(aba) < 1 or int(aba) > 31:
            return jsonify({'mensagem': 'Aba inválida. Deve ser um número entre 1 e 31.'}), 400
        result_caixa = gravar_dados_planilha_caixa(planilha_caixa, aba, venda_completa)
        result_backup = gravar_dados_planilha_caixa(backup_caixa, aba, venda_completa)
        if result_caixa and result_backup:
            escrever_fatura_db(dicionario_venda, user)
            app.logger.info(f"Venda anotada com sucesso para o usuário: {user}, Fatura: {numero_fatura}")
            return jsonify({
                'mensagem': 'Venda anotada com sucesso', 
                'resultados': {'caixa': result_caixa, 'backup': result_backup},
                'venda': dicionario_venda
            }), 200
        else:
            return jsonify({'mensagem': 'Erro ao gravar os dados na planilha'}), 500
        
        


    except HttpError as err:
        app.logger.error(f"Erro HTTP da API do Google: {err}")
        return jsonify({'mensagem': f'Erro da API do Google: {err}'}), 500
    
    except Exception as ex:
        app.logger.error(f"Erro ao anotar a venda: {ex}")
        return jsonify({'mensagem': f'Erro ao anotar a venda: {str(ex)}'}), 500
    
    
        
8
@app.route("/app/escrever", methods=["POST"])
@ip_whitelist
@token_required
def atualizar_dados(current_user):

    try:

        SCOPES = ['https://www.googleapis.com/auth/spreadsheets']

        data = request.json
        planilha_id = data.get('planilha_id')
        aba = data.get('aba')
        intervalo = data.get('intervalo')
        valor = data.get('valor')
        

        if not all([planilha_id, aba, intervalo, valor]):
            return jsonify({'mensagem': 'Parâmetros incompletos'}), 400
        
        intervalo_formatado = f"{aba}!D{intervalo}"	
        valor_formatado = [[valor],]
      
        creds = None
     
        if os.path.exists(GOOGLE_TOKEN_FILE):
            creds = Credentials.from_authorized_user_file(GOOGLE_TOKEN_FILE, SCOPES)

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(GOOGLE_CREDENTIALS_FILE, SCOPES)
                creds = flow.run_local_server(port=0)
                with open(GOOGLE_TOKEN_FILE, "w") as token:
                    token.write(creds.to_json())

        service = build("sheets", "v4", credentials=creds, cache_discovery=False)
        sheet = service.spreadsheets()

        result = sheet.values().update(
            spreadsheetId=planilha_id,
            range=intervalo_formatado, 
            valueInputOption="USER_ENTERED",
            body={'values': valor_formatado}
        ).execute()

        return jsonify({'mensagem': 'Dados atualizados com sucesso', 'resultado': result.get('updatedCells', 0)}), 200

    except HttpError as err:
        print(f"Erro HTTP da API do Google: {err}")
        return jsonify({'mensagem': f'Erro da API do Google: {err}'}), 500
    except Exception as ex:
        print(f"Erro ao atualizar a planilha: {ex}")
        return jsonify({'mensagem': f'Erro ao atualizar a planilha: {str(ex)}'}), 500


@app.route("/app/listar-abas", methods=["GET"])
@ip_whitelist
@token_required
def listar_abas_planilha(current_user):
    try:
        if request.method == "POST" and request.is_json:
            data = request.json
            planilha_id = data.get('planilha_id')
        else:

            planilha_id = "1wL2cdsLSIBtnb5MYGx0yFmN7WPcO9oPNW_RDnEpuf40"
        

        if not planilha_id:
            return jsonify({'mensagem': 'ID da planilha é obrigatório'}), 400

        def listar_abas(planilha_id):
            SCOPES = ['https://www.googleapis.com/auth/spreadsheets']
            creds = None
     
            if os.path.exists(GOOGLE_TOKEN_FILE):
                creds = Credentials.from_authorized_user_file(GOOGLE_TOKEN_FILE, SCOPES)

            if not creds or not creds.valid:
                if creds and creds.expired and creds.refresh_token:
                    creds.refresh(Request())
                else:
                    flow = InstalledAppFlow.from_client_secrets_file(GOOGLE_CREDENTIALS_FILE, SCOPES)
                    creds = flow.run_local_server(port=0)
                    with open(GOOGLE_TOKEN_FILE, "w") as token:
                        token.write(creds.to_json())

            service = build("sheets", "v4", credentials=creds, cache_discovery=False)
            # Obtém informações sobre a planilha, incluindo as abas
            spreadsheet = service.spreadsheets().get(spreadsheetId=planilha_id).execute()
            
            abas = [aba['properties']['title'] for aba in spreadsheet['sheets']]
            return abas
        
        # Obtém a lista de abas
        abas = listar_abas(planilha_id)
        
        return jsonify({"planilha":planilha_id,'abas': abas}), 200
        
    except HttpError as err:
        print(f"Erro HTTP da API do Google: {err}")
        return jsonify({'mensagem': f'Erro da API do Google: {err}'}), 500
    except Exception as ex:
        print(f"Erro ao listar abas da planilha: {ex}")
        return jsonify({'mensagem': f'Erro ao listar abas da planilha: {str(ex)}'}), 500


@app.route("/app/pegar-dados", methods=["POST"])
@ip_whitelist
@token_required
def pegar_dados_planilha(current_user):
    try:
        # Obtém os dados da requisição
        data = request.json
        planilha_id = data.get('planilha_id')
        aba = data.get('aba')
        intervalo_formatado = f"{aba}!A:D"
        # Verifica se todos os campos necessários foram fornecidos
        if not all([planilha_id, aba]):
            return jsonify({'mensagem': 'ID da planilha e aba são obrigatórios'}), 400
        
        # Função para obter dados da planilha
        def pegar_dados(planilha, intervalo):
            SCOPES = ['https://www.googleapis.com/auth/spreadsheets']
            creds = None
            
            if os.path.exists(GOOGLE_TOKEN_FILE):
                creds = Credentials.from_authorized_user_file(GOOGLE_TOKEN_FILE, SCOPES)
            
            if not creds or not creds.valid:
                if creds and creds.expired and creds.refresh_token:
                    creds.refresh(Request())
                else:
                    flow = InstalledAppFlow.from_client_secrets_file(
                        GOOGLE_CREDENTIALS_FILE, SCOPES
                    )
                    creds = flow.run_local_server(port=0)
                
                with open(GOOGLE_TOKEN_FILE, "w") as token:
                    token.write(creds.to_json())

            service = build("sheets", "v4", credentials=creds, cache_discovery=False)
            sheet = service.spreadsheets()
            
            result = (
                sheet.values()
                .get(spreadsheetId=planilha, range=intervalo_formatado)
                .execute()
            )
            values = result.get("values", [])
            
            return values
        
        # Obtém os dados da planilha
        valores = pegar_dados(planilha_id, aba)
        
        return jsonify({'valores': valores}), 200
        
    except HttpError as err:
        print(f"Erro HTTP da API do Google: {err}")
        return jsonify({'mensagem': f'Erro da API do Google: {err}'}), 500
    except Exception as ex:
        print(f"Erro ao obter dados da planilha: {ex}")
        return jsonify({'mensagem': f'Erro ao obter dados da planilha: {str(ex)}'}), 500


@app.route('/health')
def health_check():
    return jsonify({"status": "healthy"}), 200


if __name__ == '__main__':
    port = int(os.getenv('PORT', 8080))
    app.run(debug=False, host='0.0.0.0', port=port)