-- Tabelas do sistema (MySQL, no Amazon RDS).
-- Executado automaticamente pelo serviço de entrada ao iniciar (CREATE ... IF NOT EXISTS).

-- Um backup = um pedido de cópia de segurança de uma pasta.
-- Dono: serviço de entrada (cria). O trabalhador só muda a situação para 'concluido'.
CREATE TABLE IF NOT EXISTS backups (
    id                 INT AUTO_INCREMENT PRIMARY KEY,
    chave_idempotencia VARCHAR(64) NOT NULL,
    pasta              VARCHAR(200) NOT NULL,
    total_arquivos     INT NOT NULL,
    total_bytes        BIGINT NOT NULL,
    total_lotes        INT NOT NULL,
    situacao           VARCHAR(20) NOT NULL DEFAULT 'recebendo', -- recebendo | na_fila | concluido
    criado_em          DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    concluido_em       DATETIME(3) NULL,
    -- O mesmo pedido (mesma chave) nunca é criado duas vezes.
    UNIQUE KEY uk_chave (chave_idempotencia)
);

-- ÍNDICE DE BLOCOS JÁ GUARDADOS (o dado que precisa da versão mais recente).
-- Dono: serviço de trabalho. A chave é o hash SHA-256 do bloco: um mesmo
-- conteúdo só pode existir uma vez, venha do arquivo ou do backup que vier.
CREATE TABLE IF NOT EXISTS blocos (
    hash            CHAR(64) PRIMARY KEY,
    tamanho         INT NOT NULL,
    primeiro_backup INT NOT NULL,
    guardado_em     DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3)
);

-- Um arquivo de um backup. Dono: serviço de trabalho.
CREATE TABLE IF NOT EXISTS arquivos (
    backup_id     INT NOT NULL,
    caminho       VARCHAR(300) NOT NULL,
    tamanho       BIGINT NOT NULL,
    total_blocos  INT NOT NULL,
    instancia     VARCHAR(100) NOT NULL,
    processado_em DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    PRIMARY KEY (backup_id, caminho)
);

-- Receita de cada arquivo: a lista ordenada dos hashes dos seus blocos.
-- Com ela é possível remontar (restaurar) o arquivo a partir dos blocos do S3.
CREATE TABLE IF NOT EXISTS manifesto (
    backup_id INT NOT NULL,
    caminho   VARCHAR(300) NOT NULL,
    ordem     INT NOT NULL,
    hash      CHAR(64) NOT NULL,
    PRIMARY KEY (backup_id, caminho, ordem)
);

-- Lotes já terminados. Dono: serviço de trabalho.
CREATE TABLE IF NOT EXISTS lotes_concluidos (
    backup_id    INT NOT NULL,
    lote         INT NOT NULL,
    instancia    VARCHAR(100) NOT NULL,
    concluido_em DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    PRIMARY KEY (backup_id, lote)
);
