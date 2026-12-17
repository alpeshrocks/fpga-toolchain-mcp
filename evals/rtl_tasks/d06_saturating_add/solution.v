module saturating_add (
    input  wire [7:0] a,
    input  wire [7:0] b,
    output wire [7:0] sum,
    output wire       saturated
);
    wire [8:0] wide = {1'b0, a} + {1'b0, b};

    assign saturated = wide[8];
    assign sum       = saturated ? 8'hFF : wide[7:0];
endmodule
