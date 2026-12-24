# Migrador phpIPAM → NetBox

Aplicação Flask local para migrar dados de IPAM usando as APIs REST.

## Executar com Docker no Windows ou Linux

Para rodar em outra máquina, instale o Docker Desktop no Windows ou o Docker Engine no Linux e tenha o Python 3.10 ou superior disponível no host. Inicie o Docker e [baixe o projeto](#1-baixar-o-código). O setup usa a biblioteca padrão do Python e instala as dependências do migrador dentro da imagem.

Na raiz do projeto, opcionalmente copie `.env.migrator.example` para `.env.migrator` e preencha as [conexões](#configuração-das-apis-do-migrador). Também é possível informar as credenciais pela tela inicial.

**Windows com PowerShell**

```powershell
py -3 setup.py --check
py -3 setup.py
```

**Linux**

```sh
python3 setup.py --check
python3 setup.py
```

O comando `--check` identifica o sistema operacional, verifica as portas locais e lista as portas publicadas pelo Docker. Ele mostra o mapeamento previsto sem criar a imagem nem iniciar o container. O comando sem opções constrói a imagem `ipam-migrator:local`, inicia o container `ipam-migrator` e verifica se a aplicação respondeu. Abra a URL exibida no terminal.

| Opção | Efeito |
|---|---|
| Sem opção | Usa a primeira porta livre entre 5000 e 5099. Se o migrador já estiver ativo, reutiliza a porta atual. |
| `--port 5050` | Solicita exatamente a porta 5050. Se estiver ocupada, o setup informa o conflito e encerra. |
| `--bind 192.168.15.57` | Publica também no IPv4 indicado do host. O setup verifica a porta nos dois endereços. |
| `--config caminho/.env.migrator` | Monta um arquivo de configuração específico em modo somente leitura. |
| `--lab` | Conecta o migrador à rede do laboratório Docker já iniciado. |
| `--stop` | Para o container do migrador. Exporte as decisões antes de parar, pois o plano da sessão fica em memória. |

Por padrão, o primeiro início publica em `127.0.0.1`. Para atualizar a imagem ou mudar os endereços, exporte as decisões, aguarde o fim das operações e execute o setup com `--stop`. Depois, inicie novamente com as opções desejadas.

### Acessar pela rede local

No host Docker, consulte o IPv4 da interface de rede com `ipconfig` no Windows ou `ip -4 addr` no Linux. Substitua o IP e a porta do exemplo pelos valores do seu ambiente.

```powershell
py -3 setup.py --bind 192.168.15.57 --port 5002
```

```sh
python3 setup.py --bind 192.168.15.57 --port 5002
```

Na outra máquina, abra `http://192.168.15.57:5002`. O host também pode usar `http://127.0.0.1:5002`. Se necessário, permita a entrada TCP nessa porta no firewall do host, limitada aos computadores autorizados. Use uma rede confiável, pois a interface permite alterar dados e transmite informações por HTTP. Cada navegador possui sua própria sessão.

### Conectar ao laboratório local

O setup identifica automaticamente as URLs locais nas portas 8010, 8011 e 8443 do laboratório em `.env.migrator`. Para preenchê-las manualmente na interface, inicie com `--lab`. O laboratório deve estar ativo na rede `ipam-migration-lab_default`. O migrador mantém os endereços e o certificado HTTPS do phpIPAM e usa a rede interna para conectar os serviços. O setup publica apenas a porta do migrador.

Para instalações externas, informe URLs acessíveis pelo container. Use o nome DNS ou o endereço de rede do servidor. As credenciais e os certificados permanecem fora da imagem. No Docker, execute a restauração do laboratório pelo host com `python lab/snapshot_lab.py restore --name baseline` conforme o [guia do laboratório](lab/README.md). O botão de restauração fica indisponível no container.

## Instalar em outra máquina sem Docker

O migrador roda na sua estação e acessa o phpIPAM e o NetBox pelas APIs REST. Para conectar instalações existentes, basta ter acesso de rede às duas URLs e credenciais válidas. O Docker é opcional e serve para montar o [laboratório local](lab/README.md).

### 1. Baixar o código

Instale o Git e o Python 3.10 ou superior com pip. O repositório é privado. Autentique o Git com uma conta que tenha acesso ou baixe o ZIP pelo menu **Code → Download ZIP** no GitHub e extraia a pasta.

```sh
git clone https://github.com/mmamoliveira/PhpIPAMConverterToNetbox.git
cd PhpIPAMConverterToNetbox
```

Execute os próximos comandos na pasta que contém `app.py` e `requirements.txt`.

### 2. Instalar as dependências

**Windows com PowerShell**

```powershell
py -3 --version
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.migrator.example .env.migrator
notepad .env.migrator
```

Se o comando `py` estiver indisponível, use `python` após verificar a versão com `python --version`.

**Linux ou macOS**

```sh
python3 --version
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
cp .env.migrator.example .env.migrator
```

Edite `.env.migrator` com seu editor de texto. Copie o modelo apenas na primeira instalação para preservar as configurações existentes.

### 3. Configurar as conexões

Preencha o [arquivo de configuração](#configuração-das-apis-do-migrador) ou informe as conexões na tela inicial. Se preferir preencher tudo pela interface, pule a cópia do modelo. Mantenha os arquivos com credenciais na máquina local.

### 4. Iniciar a aplicação

No Windows, execute `.\.venv\Scripts\python.exe app.py`. No Linux ou macOS, execute `./.venv/bin/python app.py`.

Abra [http://127.0.0.1:5000](http://127.0.0.1:5000) no navegador da mesma máquina. Mantenha o terminal aberto. Para encerrar, aguarde o fim da operação e pressione **Ctrl + C**. Nas próximas vezes, basta repetir o comando de início.

Para verificar a instalação sem acessar os bancos, execute `.\.venv\Scripts\python.exe -m unittest discover -s tests` no Windows ou `./.venv/bin/python -m unittest discover -s tests` no Linux ou macOS.

## Utilização

1. No phpIPAM, habilite a API e crie uma aplicação com acesso de leitura. Informe o App ID e o token ou o usuário e a senha.
2. No NetBox, use um token com leitura de Tenancy e IPAM para simular. Para importar, conceda também criação e alteração dos tipos previstos no plano. A revisão de vínculos de IP consulta os equipamentos e máquinas virtuais correspondentes.
3. Confira as URLs, mantenha a validação TLS ativada e clique em **Simular migração**. A simulação consulta as APIs e prepara as alterações no plano.
4. Revise as correções automáticas, resolva as pendências e confira as quantidades de criações, vínculos, atualizações e descartes. Use **Exportar decisões** para guardar o plano. Em outra máquina, faça uma nova simulação com as mesmas conexões e use **Importar decisões**.
5. Quando a revisão estiver concluída, clique em **Iniciar migração** e confira a confirmação. A aplicação revalida o plano antes de gravar. Acompanhe o progresso na tela e exporte o resultado em CSV.

**Exclusão de IPs duplicados** é uma ação separada no NetBox. A confirmação de exclusão é executada imediatamente, inclusive durante a revisão. Confira o equipamento e a interface antes de confirmar.

## Conversão

| phpIPAM | NetBox |
|---|---|
| Customer | Tenant (nome, slug, descrição e dados de contato nos comentários) |
| VRF | VRF (nome, RD, descrição e Tenant) |
| Domínio L2 | Grupo de VLAN |
| VLAN | VLAN com grupo e Tenant |
| Sub-rede | Prefixo com VRF, VLAN e Tenant |
| IP | Endereço IPv4 ou IPv6 com máscara da sub-rede, VRF, Tenant, descrição e DNS |
| Seção e hierarquia | Comentários do prefixo |

Tags conhecidas de estado são convertidas para os estados correspondentes quando disponíveis. Estados não reconhecidos usam Active. Notas, MAC, responsável, porta, gateway e referência ao dispositivo são registrados nos comentários do IP.

O migrador cria os objetos em ordem de dependência. A identificação de existentes usa RD (ou nome) para VRFs, slug para grupos, grupo + VID para VLANs, VRF + CIDR para prefixos e VRF + IP para endereços. Correspondências ambíguas ou com divergência nas relações principais são exibidas como erro. Os customers são migrados primeiro como Tenants. Cada vínculo explícito de customer_id é resolvido para o Tenant correto. Objetos existentes sem Tenant recebem a vinculação indicada pela origem, mediante o plano da simulação. Um objeto já vinculado a outro Tenant é sinalizado como conflito. A execução pode continuar após falhas por registro e ser repetida após corrigir os problemas.

Dispositivos, interfaces, sites, zonas DNS, permissões e campos personalizados não são migrados nesta versão. O hostname é tratado no campo DNS do endereço IP. Pastas são registradas como ignoradas e sua hierarquia é preservada em comentários quando associada a prefixos.

A simulação utiliza consultas de leitura às duas APIs e valida os limites de campos, o formato DNS, os nomes únicos de VLAN por grupo, os IPs duplicados e as relações de dependência de acordo com as regras implementadas para o NetBox 4.1.10. A execução revalida o plano com o inventário atual antes de enviar alterações. Permissões, configurações específicas e mudanças simultâneas ainda podem produzir rejeições da API.

## Documentação das APIs

- [phpIPAM](https://phpipam.net/api/api_documentation/)
- [NetBox](https://netboxlabs.com/docs/netbox/integrations/rest-api/)

## Laboratório Docker

O diretório [lab/](lab/README.md) contém o Compose, um modelo de configuração e os scripts de restauração. Os bancos, snapshots, certificados e arquivos de credenciais ficam fora do Git. Para usar o laboratório em outra máquina, configure o Docker e forneça seus próprios backups localmente. O botão **Restaurar snapshot** depende de um snapshot `baseline` criado nesse laboratório.

## Configuração das APIs do migrador

O arquivo `.env.migrator` contém somente as conexões da aplicação Flask. O arquivo `lab/.env` é dedicado ao laboratório Docker.

```dotenv
PHPIPAM_URL=https://phpipam.exemplo.local
PHPIPAM_CA_BUNDLE=
PHPIPAM_APP_ID=migracao
PHPIPAM_TOKEN=
PHPIPAM_USER=
PHPIPAM_PASSWORD=

NETBOX_URL=https://netbox.exemplo.local
NETBOX_TOKEN=

VERIFY_TLS=true
```

Substitua as URLs de exemplo pelos endereços das instalações, sem o sufixo `/api`. Use `127.0.0.1` apenas quando o serviço estiver na mesma máquina que o migrador. No phpIPAM, preencha `PHPIPAM_APP_ID` e `PHPIPAM_TOKEN` ou use `PHPIPAM_USER` e `PHPIPAM_PASSWORD` com o token vazio. O token do NetBox vai em `NETBOX_TOKEN`. Para uma autoridade certificadora interna do phpIPAM, informe o caminho do certificado público em `PHPIPAM_CA_BUNDLE`.

A página carrega os valores automaticamente ao abrir. As credenciais configuradas no arquivo são utilizadas pelo Flask no servidor e os campos de senha exibem um indicador de configuração. Os valores preenchidos manualmente no formulário têm prioridade. Após modificar o arquivo, recarregue a página e faça uma nova simulação.

### Restaurar o laboratório

A seção **Restaurar laboratório Docker** oferece o botão **Restaurar snapshot**. Após a confirmação, a aplicação executa o script de restauração dos dois bancos do laboratório local. O snapshot baseline fica disponível para repetir o procedimento.

Para o phpIPAM do laboratório configurado com autenticação SSL, use `PHPIPAM_URL=https://localhost:8443` e `PHPIPAM_CA_BUNDLE=lab/certs/phpipam-lab-ca.crt`. A configuração de certificado é opcional para outras instalações e permite manter a validação TLS habilitada.

### Relatório de comparação

A simulação exibe um resumo por tipo de objeto, incluindo os registros coletados do phpIPAM, o inventário atual do NetBox, os objetos compatíveis já existentes, os objetos a criar e os erros. Clique nas quantidades para filtrar os detalhes. A visualização de campos compara o registro original, a conversão prevista e os dados atualmente registrados no destino. Use os filtros de tipo, situação e pesquisa para localizar objetos e exportar os registros filtrados em CSV.

As simulações, migrações e restaurações são executadas em segundo plano. A interface acompanha a operação em andamento e recupera o relatório após recarregar a página. Envios duplicados da mesma solicitação reutilizam o trabalho original. As credenciais digitadas manualmente permanecem na memória da sessão do migrador até uma nova configuração ou reinicialização do Flask.


O filtro **Customer / Tenant** mostra o cliente e todos os registros de origem que possuem sua referência explícita. A vinculação de um Tenant a um objeto existente sem Tenant é apresentada como **A vincular**. Conflitos de titularidade são encaminhados para revisão. A coleta de endereços usa o endpoint global de IPs do phpIPAM e sinaliza endereços sem a sub-rede de origem como erro de dependência.

### Revisar e selecionar o plano

Depois de simular, clique na linha da categoria para consultar os registros. Os contadores filtram as situações correspondentes. Use a caixa de seleção da categoria ou de um objeto individual, ou os botões **Incluir filtrados** e **Descartar filtrados** para selecionar registros em lote. As seleções ficam armazenadas com o plano da sessão.

O plano é recalculado automaticamente sobre os dados coletados. Objetos descartados não geram criações nem alterações; dependências compatíveis já existentes ainda podem ser usadas. Os registros que dependem de objetos descartados indisponíveis ficam bloqueados. Clique em uma linha para consultar a comparação de campos, o motivo de uma falha, a orientação de correção e as suas dependências.

Ao iniciar a migração, o Flask verifica a revisão da seleção e consulta as duas APIs novamente. Apenas criações e vínculos selecionados no plano revisado são autorizados. Mudanças que exigirem uma ação diferente ficam sinalizadas para nova simulação.

### Regras automáticas de correção

As regras são implementadas em Python em `migration.py` e executadas durante a simulação e os recálculos do plano. Elas trabalham com os dados coletados pelas APIs e não dependem de serviços de inteligência artificial.

Na seção **Regras automáticas de correção**, escolha as políticas que a ferramenta deve aplicar. Por padrão, nomes DNS incompatíveis são preservados nos comentários com o campo DNS vazio, nomes de VLAN repetidos no grupo recebem um sufixo baseado no VID e RDs incompatíveis são preservados na descrição quando houver espaço. Também é possível habilitar a sugestão para nomes de VLAN extensos e a associação de IPs duplicados ao candidato previamente escolhido.

O motor reavalia as dependências após cada rodada de correções. A revisão continua disponível para verificar os resultados e resolver ambiguidades, selecionar objetos ou alterar as decisões. A ação **Aplicar regras selecionadas** permite executar as políticas novamente. As decisões podem ser exportadas e importadas em formato JSON para repetir os testes com o snapshot do laboratório.

### Resolver conflitos e atualizar objetos existentes

A seção **Causas-raiz e impacto** agrupa os erros que decorrem de uma mesma dependência. Clique no objeto responsável para consultar os registros relacionados, os erros dependentes e a comparação com o NetBox.

Nas correspondências identificadas, use **Associar e manter dados do NetBox** para reutilizar o registro escolhido. Para preparar alterações, selecione os campos e clique em **Atualizar campos no NetBox**. Os valores atuais e propostos aparecem na comparação. Correspondências ambíguas exigem a escolha do candidato correto. Um objeto previsto no próprio plano pode ser reutilizado por registros duplicados de origem.

O botão **Revisar em lote** agrupa as correspondências únicas dos registros filtrados. Selecione os objetos e os campos que deseja atualizar ou associe os objetos mantendo os dados atuais. A coluna **A atualizar** contabiliza as alterações propostas.

### IPs duplicados em sub-redes com máscaras diferentes

A seção **IPs duplicados com máscaras diferentes** agrupa endereços que aparecem na mesma VRF em sub-redes com CIDRs distintos. Escolha a sub-rede correta para manter as cópias dos IPs desse grupo. A ferramenta recalcula o plano e descarta somente as cópias alternativas, preservando os IPs exclusivos de cada sub-rede e as seleções dos prefixos. Resoluções anteriores dos IPs duplicados são limpas para revisar a nova correspondência.
