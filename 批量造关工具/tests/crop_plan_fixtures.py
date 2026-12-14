"""Coordinate fixtures for the two reported source templates."""
from board_codec import encode


def layout(name, layers, towers):
    tiles = []
    for z,layer in enumerate(layers):
        for cell in layer.split():
            x,y = map(int,cell.split(','))
            tiles.append(dict(x=x,y=y,z=z,tile_id=-10))
    heads = []
    for x,y,direction,depth in towers:
        heads.append(dict(x=x,y=y,direction=direction))
        tiles.extend(dict(x=x,y=y,z=z,tile_id=-10) for z in range(depth))
    return encode(dict(tiles=tiles,towers=heads),name)


def xkd061():
    return layout('xkd061',[
        '8,6 8,12',
        '7,5 9,5 7,7 9,7 7,11 9,11',
        '6,4 8,4 10,4 6,6 8,6 10,6 6,8 8,8 10,8 6,10 8,10 10,10',
        '7,3 9,3 5,5 7,5 9,5 11,5 5,7 7,7 9,7 11,7 5,9 7,9 9,9 11,9',
        '6,4 8,4 10,4 4,6 6,6 8,6 10,6 12,6 4,8 6,8 8,8 10,8 12,8 8,10',
        '7,3 9,3 5,5 7,5 9,5 11,5 5,7 7,7 9,7 11,7 7,9 9,9',
    ],[(2,12,2,9),(5,14,2,9),(11,14,2,9),(14,12,2,9)])


def n6244():
    return layout('n6244',[
        '5,6 11,12',
        '4,5 6,5 4,7 6,7 10,11 12,11 10,13 12,13',
        '7,4 5,6 7,6 3,8 5,8 7,8 9,10 11,10 13,10 9,12 11,12 9,14',
        '8,3 8,5 6,7 8,7 2,9 4,9 6,9 8,9 10,9 12,9 14,9 8,11 10,11 8,13 8,15',
        '9,4 9,6 9,8 11,8 13,8 3,10 5,10 7,10 7,12 7,14',
        '10,5 10,7 12,7 8,9 4,11 6,11 6,13',
    ],[(2,2,3,12),(14,2,2,12),(2,16,0,12),(14,16,1,12)])
