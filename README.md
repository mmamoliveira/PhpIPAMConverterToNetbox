# Migrador phpIPAM → NetBox

Aplicação Flask local para migrar dados de IPAM usando as APIs REST.

## Executar no Windows

Requer Python 3.10 ou superior. No PowerShell, a partir desta pasta:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Abra http://127.0.0.1:5000 no navegador.

## Utilização

1. No phpIPAM, habilite a API e crie uma aplicação com acesso de leitura aos dados desejados. Informe a URL base (sem /api), App ID e token ou usuário e senha.
2. No NetBox, crie um token com permissões de leitura e criação dos modelos Tenancy e IPAM, além de alteração dos objetos que receberão vínculos de Tenant. Informe a URL base (sem /api) e o token.
3. Mantenha a verificação TLS habilitada para certificados válidos.
4. Clique em **Simular migração** e revise os resultados.
5. Clique em **Iniciar migração** para criar os objetos ausentes. O resultado pode ser exportado em CSV.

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

Dispositivos, interfaces, sites, DNS, permissões e campos personalizados não são migrados nesta versão. Pastas são registradas como ignoradas e sua hierarquia é preservada em comentários quando associada a prefixos.

A simulação utiliza consultas de leitura às duas APIs e valida os limites de campos, o formato DNS, os nomes únicos de VLAN por grupo, os IPs duplicados e as relações de dependência de acordo com as regras implementadas para o NetBox 4.1.10. A execução revalida o plano com o inventário atual antes de enviar alterações. Permissões, configurações específicas e mudanças simultâneas ainda podem produzir rejeições da API.

## Documentação das APIs

- [phpIPAM](https://phpipam.net/api/api_documentation/)
- [NetBox](https://netboxlabs.com/docs/netbox/integrations/rest-api/)

## Laboratório Docker

Todos os arquivos do laboratório estão em [lab/](lab/README.md), incluindo Compose, configuração, scripts de importação e snapshots.

## Configuração das APIs do migrador

O arquivo `.env.migrator` contém somente as conexões da aplicação Flask. O arquivo `lab/.env` é dedicado ao laboratório Docker.

```dotenv
PHPIPAM_URL=http://127.0.0.1:8011
PHPIPAM_APP_ID=migracao
PHPIPAM_TOKEN=
PHPIPAM_USER=
PHPIPAM_PASSWORD=

NETBOX_URL=http://127.0.0.1:8010
NETBOX_TOKEN=

VERIFY_TLS=true
```

Informe as credenciais válidas das instâncias atuais. No phpIPAM, preencha o token ou utilize usuário e senha para que o migrador obtenha um token dinâmico. No NetBox, informe um token de API com permissões de leitura, criação e alteração dos objetos que receberão vínculos de Tenant. As URLs são as URLs base das instalações, sem o sufixo `/api`.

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

Nas correspondências identificadas, a ferramenta oferece **Associar a este objeto** para reutilizar o registro escolhido e **Preparar atualização** para selecionar os campos que serão alterados. Os valores atuais e propostos aparecem na comparação. Correspondências ambíguas exigem a escolha do candidato correto. Um objeto previsto no próprio plano pode ser reutilizado por registros duplicados de origem.

O botão **Preparar atualizações** aplica uma resolução ao conjunto filtrado de correspondências únicas, usando os campos conflitantes ou os valores preenchidos na origem. A coluna **A atualizar** contabiliza as alterações propostas. Revise as resoluções antes de iniciar a migração. A execução confirma que os campos atuais e os valores propostos permanecem compatíveis com a revisão antes de enviar o PATCH.

### IPs duplicados em sub-redes com máscaras diferentes

A seção **IPs duplicados com máscaras diferentes** agrupa endereços que aparecem na mesma VRF em sub-redes com CIDRs distintos. Escolha a sub-rede correta para manter as cópias dos IPs desse grupo. A ferramenta recalcula o plano e descarta somente as cópias alternativas, preservando os IPs exclusivos de cada sub-rede e as seleções dos prefixos. Resoluções anteriores dos IPs duplicados são limpas para revisar a nova correspondência.
