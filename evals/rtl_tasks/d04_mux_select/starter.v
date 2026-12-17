module bus_mux (
    input  wire [1:0] sel,
    input  wire [7:0] a,
    input  wire [7:0] b,
    input  wire [7:0] c,
    input  wire [7:0] d,
    output reg  [7:0] y
);
    always @* begin
        case (sel)
            2'd0:    y = a;
            2'd1:    y = b;
            2'd2:    y = b;
            default: y = d;
        endcase
    end
endmodule
