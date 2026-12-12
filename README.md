# UKAzXDA

Portfólio pessoal de projetos de software, firmware, eletrônica e personalização Android.

O site apresenta os projetos em uma interface responsiva, com filtros por categoria, busca, tema claro/escuro e visualização integrada.

## Projetos

| Projeto | Categoria | Descrição |
| --- | --- | --- |
| [ArestaCAD](https://github.com/UKAzXDA/ArestaCAD) | Software | Modelador 3D paramétrico para criar e exportar objetos. |
| Aetheris3D | Jogos | Jogo 3D com exploração, combate e progressão. |
| Limpo ROMs | Android | ROMs para o Galaxy J7 Prime. |
| [Neptune 3 Pro](https://github.com/UKAzXDA/neptune-3-pro-marlin-speed4pro) | Firmware | Marlin 2.1.1 Speed 4 Pro. |

## Tecnologias

- HTML5
- CSS3
- JavaScript
- Tailwind CSS
- Font Awesome

## Executando localmente

Como o site é composto por arquivos estáticos, basta servir o diretório do projeto com qualquer servidor HTTP.

Exemplo com Python:

```bash
python -m http.server 8000
```

Depois, acesse `http://localhost:8000/ukazxda/site.html`.

## Estrutura

```text
.
├── index.html
└── ukazxda/
    ├── site.html
    ├── pixel/
    └── dev/
        ├── ArestaCAD/
        ├── Games/
        └── on7xelte/
```

## Publicação

O site pode ser publicado no GitHub Pages. A página inicial redireciona automaticamente para `ukazxda/site.html`.

## Autor

Desenvolvido por [UKAzXDA](https://github.com/UKAzXDA).

## Licença

Este projeto está protegido por uma licença de **Todos os direitos reservados**.
Consulte o arquivo [LICENSE](LICENSE) para conhecer os termos.
