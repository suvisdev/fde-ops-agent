# 상태 페이지 이미지. site/ 를 nginx 기본 폴더에 넣는다.
# site/version.txt 는 배포 때 서버가 만든다(배포한 커밋 번호).
FROM nginx:1.27-alpine
COPY site/ /usr/share/nginx/html/
