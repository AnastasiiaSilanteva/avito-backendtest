.PHONY: up seed

up:
	docker-compose up --build

seed:
	docker-compose exec app python seed.py