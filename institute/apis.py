import base64
import datetime
from pathlib import Path
import traceback
from fastapi import APIRouter, HTTPException, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from institute.models import Modules, SubModules, Roles, Institute
from institute.schemas import AddInstituteSchema, AddModuleSchema, AddSubModuleSchema, AddRoleSchema
from institute.db import get_db

institute_router = APIRouter()
class AddModuleView:
    def __init__(self, db: Session = Depends(get_db)):
        self.db = db

    async def __call__(self, module: AddModuleSchema):
        return self.add_module(module)

    def add_module(self, module: AddModuleSchema):
        try:
            new_module = Modules(**module.model_dump())
            self.db.add(new_module)
            self.db.commit()
            self.db.refresh(new_module)
            return JSONResponse(
                status_code=201,
                content={"message": "Module added successfully", "module": AddModuleSchema.model_validate(new_module)}
            )
        except Exception as e:
            self.db.rollback()
            return JSONResponse(
                status_code=500,
                content={"message": "Failed to add module", "error": str(e)}
            )
institute_router.add_api_route(
    "/add_module",
    AddModuleView(),
    methods=["POST"],
    response_model=AddModuleSchema
)

class AddSubModuleView:
    def __init__(self, db: Session = Depends(get_db)):
        self.db = db

    async def __call__(self, sub_module: AddSubModuleSchema):
        return self.add_sub_module(sub_module)

    def add_sub_module(self, sub_module: AddSubModuleSchema):
        try:
            module_id = sub_module.module_id
            if not self.db.query(Modules).filter(Modules.id == module_id).first():
                return JSONResponse(
                    status_code=400,
                    content={"message": "Invalid Module", "error": "Module with given ID does not exist"}
                )
            new_sub_module = SubModules(**sub_module.model_dump())
            self.db.add(new_sub_module)
            self.db.commit()
            self.db.refresh(new_sub_module)
            return JSONResponse(
                status_code=201,
                content={"message": "Sub-module added successfully", "sub_module": AddSubModuleSchema.model_validate(new_sub_module)}
            )
        except Exception as e:
            self.db.rollback()
            return JSONResponse(
                status_code=500,
                content={"message": "Failed to add sub-module", "error": str(e)}
            )
    
institute_router.add_api_route(
    "/add_sub_module",
    AddSubModuleView(),
    methods=["POST"],
    response_model=AddSubModuleSchema
)

class AddRoleView:
    def __init__(self, db: Session = Depends(get_db)):
        self.db = db

    async def __call__(self, role: AddRoleSchema):
        return self.add_role(role)

    def add_role(self, role: AddRoleSchema):
        try:
            new_role = Roles(**role.model_dump())
            self.db.add(new_role)
            self.db.commit()
            self.db.refresh(new_role)
            return JSONResponse(
                status_code=201,
                content={"message": "Role added successfully", "role": AddRoleSchema.model_validate(new_role)}
            )
        except Exception as e:
            self.db.rollback()
            return JSONResponse(
                status_code=500,
                content={"message": "Failed to add role", "error": str(e)}
            )

institute_router.add_api_route(
    "/add_role",
    AddRoleView(),
    methods=["POST"],
    response_model=AddRoleSchema
)

class AddInstituteView:
    def __init__(self, db: Session = Depends(get_db)):
        self.db = db

    async def __call__(self, institute: AddInstituteSchema):
        return self.add_institute(institute)

    def add_institute(self, institute: AddInstituteSchema):
        try:

            new_institute = Institute(**institute.model_dump())
            new_institute.created_at = datetime.datetime.now()
            new_institute.updated_at = datetime.datetime.now()

            try:
                module_ids = institute.module_ids.split(",")
                module_ids = [int(str(module_id.strip())) for module_id in module_ids]
            except Exception as e:
                return JSONResponse(
                    status_code=400,
                    content={"message": "Recived Invalid modules", "error": str(e)}
                )
            

            if institute.logo:
                try:
                    logo_bytes = base64.b64decode(institute.logo)
                    logo_name = f"{new_institute.name.replace(' ', '_').lower()}_logo.png"
                    output_path = Path("institute_logos") / logo_name
                    new_institute.logo = str(output_path)
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    with open(output_path, "wb") as f:
                        f.write(logo_bytes)
                except (base64.binascii.Error, ValueError) as e:
                    print(f"Invalid base64 logo: {e}")
                
            admin_user = new_institute.create_admin(self.db)
            if not admin_user:
                return JSONResponse(
                    status_code=500,
                    content={"message": "Failed to create admin user for the institute"}
                )
            

            self.db.add(new_institute)
            self.db.commit()
            self.db.refresh(new_institute)
            return JSONResponse(
                status_code=201,
                content={"message": "Institute added successfully", "institute": AddInstituteSchema.model_validate(new_institute)}
            )
        except Exception as e:
            self.db.rollback()
            raise HTTPException(status_code=500, detail=str(e))


institute_router.add_api_route(
    "/add_institute",
    AddInstituteView(),
    methods=["POST"],
    response_model=AddInstituteSchema
)
