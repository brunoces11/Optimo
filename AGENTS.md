# Commit e push automáticos deste projeto

- Ao concluir uma tarefa solicitada pelo usuário que altere código, testes, configurações ou outros arquivos versionáveis deste projeto, faça automaticamente o full push commit, sem pedir confirmação adicional. Uma instrução explícita do usuário para não fazer commit ou push prevalece.
- Antes do commit, revise o `git status` e as diferenças, inclua todas as alterações pertinentes e execute as verificações aplicáveis. Não versione credenciais, arquivos `.env`, bancos de dados, logs, dependências instaladas nem artefatos temporários.
- Crie uma mensagem de commit específica para as alterações realizadas. Confira a situação da branch remota, integre eventuais mudanças sem sobrescrever trabalho alheio e faça o push para `origin` da branch em uso; em `main`, publique em `origin/main`.
- Ao final de toda resposta referente a uma tarefa que exija full push commit, inclua uma única linha sucinta confirmando o resultado, o hash do commit e a mensagem personalizada usada: `Commit e push: concluídos | <hash> | <mensagem>`. Se o commit ou push falhar, informe nessa linha o status real e o hash, quando existir. Nunca confirme um push não realizado.
- Nunca use `--force`, `--no-verify` ou equivalentes sem pedido explícito. Se uma verificação, o commit ou o push falhar, não contorne a falha: informe o erro exato e deixe claro o que não foi publicado.

# Atualização da aplicação local

- Após alterações que precisem ser vistas no frontend, identifique a instância local pertinente, confirme que ela serve o código atualizado e recarregue a aba da aplicação, usando atualização forçada quando necessário. Verifique o resultado antes de informar que o refresh foi concluído.
- Não reinicie nem encerre serviços ou processos sem avaliar seu impacto e a autorização aplicável. Se o acesso ao servidor ou ao navegador estiver bloqueado, relate a limitação concreta e o que foi ou não verificado; não declare refresh concluído sem evidência.
