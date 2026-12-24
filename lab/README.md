# Laboratório Docker local

O arquivo `compose.yaml` define o NetBox 4.1.10, phpIPAM 1.8.3 e seus bancos/Redis em um projeto isolado.

- NetBox: http://127.0.0.1:8010
- phpIPAM: http://127.0.0.1:8011

O arquivo `.env` desta pasta configura os containers. Para um laboratório novo, copie `.env.example` para `.env` e preencha os valores com credenciais próprias. Use uma chave secreta do NetBox com pelo menos 50 caracteres e um token de 40 caracteres hexadecimais. O migrador utiliza o arquivo `../.env.migrator`.

O banco phpIPAM foi inicializado com o schema original e a API de leitura foi habilitada para o laboratório. O acesso HTTP fica restrito ao localhost. A partir da pasta `lab`, para retomar o laboratório já inicializado, use `docker compose up -d`. Para pausar, use `docker compose stop`. Os dados ficam em volumes persistentes.

### Restaurar backups existentes no laboratório

Use dumps lógicos de banco de uma instalação compatível com as versões do laboratório. É possível restaurar os dois juntos ou apenas um deles.

```powershell
python restore_lab.py --netbox "C:\Backups\netbox.dump" --phpipam "C:\Backups\phpipam.sql"
```

O NetBox aceita SQL PostgreSQL, arquivos custom/tar do `pg_dump` e arquivos comprimidos com gzip. Se o SQL tiver proprietários diferentes do usuário local `netbox`, gere o SQL com `pg_dump --no-owner --no-acl`. O phpIPAM aceita SQL de um único banco gerado por `mysqldump` ou `mariadb-dump`, inclusive com `--databases` e compactação gzip. Backups físicos de volumes e dumps de todo o cluster não são suportados.

Para testar somente a restauração dos arquivos e validar as tabelas, sem ativar os bancos:

```powershell
python restore_lab.py --netbox "C:\Backups\netbox.dump" --phpipam "C:\Backups\phpipam.sql.gz" --stage-only
```

O script cria bancos de dados novos, valida as tabelas principais e só então altera a configuração do Compose. O banco original continua no mesmo volume. A configuração anterior é salva em `.env.before-...` e o script tenta recuperá-la automaticamente se a ativação falhar. Para voltar manualmente, copie o arquivo de configuração anterior sobre `.env` e execute `docker compose up -d --wait`.

Os dados importados incluem as contas e configurações de API do ambiente de origem. Após a restauração, confirme quais credenciais e tokens estão válidos e ajuste a aplicação migradora. O script utiliza os arquivos fornecidos como dumps confiáveis do ambiente de origem.



## Snapshot anterior aos testes

O snapshot `snapshots/baseline` contém os dois bancos ativos capturados antes dos testes de migração, com os aplicativos pausados para garantir consistência. O manifesto inclui os nomes dos bancos originais, as contagens de objetos e os hashes SHA-256 dos arquivos.

A partir da raiz do projeto, restaure esse estado com:

```powershell
python lab/snapshot_lab.py restore
```

O script verifica os hashes, importa os bancos em novas bases e compara as contagens com o manifesto. Antes da ativação, copia os tokens atuais do NetBox e as aplicações de API e tokens de usuário do phpIPAM para as novas bases. Os proprietários são identificados pelo nome de usuário. Se um token do NetBox depender de um usuário ausente ou inativo no snapshot, a troca é cancelada. Os bancos anteriores e o snapshot original ficam disponíveis para recuperação.

Para conferir a integridade sem restaurar:

```powershell
python lab/snapshot_lab.py verify
```

Para testar a restauração sem alterar os bancos ativos:

```powershell
python lab/snapshot_lab.py restore --stage-only
```

Para criar outro snapshot no futuro:

```powershell
python lab/snapshot_lab.py create --name outro_snapshot
```

Todos os snapshots ficam em `lab/snapshots`. Os backups de origem foram organizados em `lab/backups/importados`. Os snapshots incluem os bancos de dados, com suas contas e tokens. Arquivos de mídia e filas Redis não fazem parte dos dumps.
Na própria interface do migrador, use **Restaurar snapshot** na seção Laboratório Docker. Confirme a operação para restaurar as duas bases do snapshot baseline. A página informa quando a restauração termina.
### HTTPS para as APIs do phpIPAM

O phpIPAM continua disponível na interface HTTP em http://127.0.0.1:8011. Para aplicações da API configuradas com SSL, use `https://localhost:8443`. O serviço `phpipam-https` (Caddy) termina TLS e encaminha as chamadas ao phpIPAM. Sua autoridade certificadora local fica em volume persistente.

O migrador valida essa conexão usando o certificado público em `lab/certs/phpipam-lab-ca.crt`, configurado no arquivo `.env.migrator`. O certificado não foi instalado na lista de autoridades do Windows. Se os volumes do Caddy forem recriados, exporte novamente seu certificado público a partir da pasta `lab`:

```powershell
docker compose cp phpipam-https:/data/caddy/pki/authorities/local/root.crt ./certs/phpipam-lab-ca.crt
```
