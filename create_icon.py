from PIL import Image, ImageDraw

# 创建一个透明背景的图像
size = 64
image = Image.new('RGBA', (size, size), color=(0, 0, 0, 0))
draw = ImageDraw.Draw(image)

# 绘制剪贴板形状
# 外框
draw.rectangle([8, 8, size-8, size-8], outline=(0, 120, 212), width=2)
# 顶部夹子
draw.rectangle([size//2-10, 4, size//2+10, 12], fill=(0, 120, 212))
# 内容线条
draw.line([16, 24, size-16, 24], fill=(0, 120, 212), width=2)
draw.line([16, 36, size-16, 36], fill=(0, 120, 212), width=2)
draw.line([16, 48, size-16, 48], fill=(0, 120, 212), width=2)

# 保存为ICO文件
image.save('clipboard.ico')
print("图标已创建: clipboard.ico") 