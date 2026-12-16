from DHParser import line_col, linebreaks
from DHParser.parsers import parse_XML

with open('test_input.xml', 'r', encoding='utf-8') as f:
    input_xml = f.read()
lbreaks = linebreaks(input_xml)
tree = parse_XML(input_xml)
# tree.with_pos(0)  # unnötig, da durch parse_XML schon initialisiert
print(f'{lbreaks}')
for node in tree.walk_tree(include_root=True):
    l, c = line_col(lbreaks, node.pos)
    print(f'{node.name} bei {l}:{c}')
