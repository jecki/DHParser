import sys, os

from DHParser import parse_xml, ContentMapping

def markup_name(DOM, name):
    cm = ContentMapping(DOM)
    i = cm.content.find(name)
    while i >= 0:
        p = cm.get_path(i)
        if not any(node.name == 'persName' for node in p):
            print(cm.content[i:i+len(name)])
            node_location = cm.markup(i, i + len(name), 'persName')
        i = cm.content.find(name, i + len(name))

# SW HKA I-7_testversion_fixed.xml

if __name__ == '__main__':
    with open('SW HKA I-7_testversion_fixed.xml', 'r', encoding='utf-8') as f:
        xml = f.read()
    DOM = parse_xml(xml, keep_formatting=True)
    markup_name(DOM, 'Jean Paul')
    xml_out = DOM.as_xml(inline_tags={DOM.name})
    with open('result.xml', 'w', encoding='utf-8') as f:
        f.write(xml_out)
