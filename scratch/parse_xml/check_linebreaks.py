from DHParser.toolkit import linebreaks
with open('test_input.xml', 'r', encoding='utf-8') as f:
    xml = f.read()
print(linebreaks(xml))

parse_xml

# [-1, 38, 80, 81, 82, 89, 97, 115, 156, 157, 204, 205, 206, 248, 249, 342, 418, 484, 579, 731, 805, 877, 989, 1056, 1081, 1082, 1089, 1098, 1106, 1113, 1114]
