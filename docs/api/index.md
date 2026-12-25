# API reference

Signatures and fields are generated from the source used to build this site.
The surrounding text describes behavior and limits.

| Page | Covers |
| --- | --- |
| [openhanji](openhanji.md) | Opening inputs, options, section iteration and resources. |
| [Document model](document.md) | Sections, owned content, metadata and exports. |
| [Parsers](parsers.md) | HWP/HWPX adapters and internal indexes. |
| [Converters](converters.md) | Markdown, text, JSON and explicit character decoding. |
| [Exceptions](exceptions.md) | Parser errors and strict-mode behavior. |
| [CLI internals](cli.md) | Python entry points behind the console commands. |

## Public API

Top-level names in `openhanji.__all__`, document model types and documented
methods are public. Parser helpers and private methods are internal.

`Section.blocks` retains drawing wrappers and source ownership. `Document.blocks`
is a flattened body view containing `Paragraph`, `Table`, `Chart` and `ImageRef`;
it traverses drawing wrappers but not table cells. Use `walk()` or recursive
iterators for nested content.
